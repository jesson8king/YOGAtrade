#!/usr/bin/env python3
"""
yoga_query.py — YOGA 系统数据查询 CLI
Hermes Agent 统一调用入口 (V20 大管家)

L1 只读查询:
    yoga_query.py quote sz002625        # 实时行情+资金流
    yoga_query.py position              # 持仓状态
    yoga_query.py regime                # 大盘环境
    yoga_query.py news                  # 隔夜新闻
    yoga_query.py kline 002625.SZ       # K线(近20日)
    yoga_query.py vision 002625.SZ      # K线视觉读盘(Gemini Vision)
    yoga_query.py all sz002625          # 全量查询
    yoga_query.py top10                 # Top10候选股
    yoga_query.py predict-stats         # 预测准确率
    yoga_query.py predict-history       # 最近预测记录
    yoga_query.py alerts                # 最近告警
    yoga_query.py system-status         # 系统健康状态

L2 触发任务:
    yoga_query.py run-summary           # 立即生成盯盘摘要
    yoga_query.py run-review            # 立即生成收盘复盘
    yoga_query.py run-scan              # 立即扫描选股
    yoga_query.py run-verify            # 立即验证预测
    yoga_query.py run-news              # 立即拓取新闻
    yoga_query.py run-memory            # Hermes 记忆蒸馏
    yoga_query.py run-kpl-archive       # 开盘啦数据归档

L3 仓位操作:
    yoga_query.py add 002625.SZ 19.2 18.5   # 加仓(代码 买入价 止损)
    yoga_query.py delete 002625.SZ          # 清仓
    yoga_query.py set-stop 002625.SZ 18.0   # 修改止损
"""

import sys
import os
import json
import glob

# 确保在正确的目录
BASE = os.path.dirname(os.path.abspath(__file__))
TRACK_PATH = os.path.join(BASE, 'track')
os.chdir(BASE)
sys.path.insert(0, BASE)
from datetime import datetime


def _fix_market_prefix(code: str) -> str:
    """智能修正交易所前缀
    603202 → sh603202, sz603202 → sh603202 (6开头是上海)
    000001 → sz000001, sh000001 → 保持(上证指数)
    """
    code = code.strip().lower()
    # 已有前缀的情况：检测并纠正
    if code.startswith('sz') or code.startswith('sh'):
        prefix = code[:2]
        num = code[2:]
        if len(num) == 6 and num.isdigit():
            correct_prefix = 'sh' if num[0] == '6' else 'sz'
            if prefix != correct_prefix and num not in ('000001',):
                # 000001 特殊：sh000001=上证指数, sz000001=平安银行，都合法
                code = correct_prefix + num
        return code
    # 纯数字：自动加前缀
    if len(code) == 6 and code.isdigit():
        if code[0] == '6':
            return 'sh' + code
        else:
            return 'sz' + code
    return code


def cmd_quote(codes):
    """查询实时行情 + 资金流"""
    from jaeger_core import fetch_snapshots, fetch_fund_flow_batch

    codes = [_fix_market_prefix(c) for c in codes]
    snaps = fetch_snapshots(codes)
    ff = fetch_fund_flow_batch(codes)

    for s in snaps:
        price = float(s.get('price', 0))
        pre = float(s.get('pre_close', 0))
        pct = (price - pre) / pre * 100 if pre > 0 else 0
        print(f"=== {s.get('name', '')}({s.get('code', '')}) ===")
        print(f"现价: {price:.2f} | 涨跌: {pct:+.2f}%")
        print(f"最高: {s.get('high', '')} | 最低: {s.get('low', '')} | 量: {s.get('volume', '')}")

    for code, f in (ff or {}).items():
        if f:
            mn = f.get('main_net', 0)
            mp = f.get('main_pct', 0)
            print(f"主力: {'净流入' if mn > 0 else '净流出'}{abs(mn):.0f}万 | 净比: {mp:+.1f}%")


def cmd_position():
    """查询持仓"""
    import os
    # 优先查找 track/positions.json，兼容旧路径
    pos_paths = ['track/positions.json', 'positions.json']
    pos_file = None
    for p in pos_paths:
        if os.path.exists(p):
            pos_file = p
            break
    if not pos_file:
        print("❌ 无持仓文件")
        return
    try:
        with open(pos_file) as f:
            d = json.load(f)
    except Exception as e:
        print(f"❌ 读取持仓失败: {e}")
        return

    positions = d.get('positions', [])
    watch = d.get('watch_list', [])

    print(f"=== 📌 持仓 ({len(positions)}只) ===")
    for p in positions:
        print(f"  {p['name']}({p['ts_code']}) 买入:{p.get('buy_price', '?')} 止损:{p.get('stop_loss', '?')} 目标:{p.get('target', '?')}")

    if watch:
        print(f"\n=== 👁️ 关注 ({len(watch)}只) ===")
        for w in watch[:10]:
            print(f"  {w.get('name', '')}({w.get('ts_code', '')})")


def cmd_regime():
    """查询大盘环境"""
    try:
        with open('regime_today.json') as f:
            r = json.load(f)
    except FileNotFoundError:
        print("❌ 无 regime 数据")
        return

    print(f"=== 📊 大盘环境 ===")
    print(f"评级: {r.get('regime_type', '?')} | 评分: {r.get('regime_score', '?')}")

    live = r.get('intraday_live', {})
    if live:
        print(f"盘中: {live.get('live_regime', '')} | 分数: {live.get('live_score', '')} | {live.get('live_desc', '')}")
        pcts = live.get('index_pcts', {})
        names = {'000001': '上证', '399001': '深成', '399006': '创业板'}
        for k, v in pcts.items():
            print(f"  {names.get(k, k)}: {v:+.2f}%")


def cmd_news():
    """查询隔夜新闻"""
    files = sorted(glob.glob('track/overnight_news_*.json'))
    if not files:
        print("❌ 无隔夜新闻")
        return

    with open(files[-1]) as f:
        d = json.load(f)

    print(f"=== 🌙 隔夜新闻 ({d.get('date', '')}) | {d.get('total', 0)}条 ===")

    gs = d.get('global_summary', '')
    if gs:
        print(f"外盘: {gs}")

    ai = d.get('ai_summary', '')
    if ai:
        print(f"摘要: {ai[:300]}")

    for sig in d.get('resonance_signals', [])[:5]:
        print(f"🔥 共振: {sig['keyword']}({sig['sources']}源/{sig['hits']}次)")

    # 预判
    pfiles = sorted(glob.glob('track/news_prediction_*.json'))
    if pfiles:
        with open(pfiles[-1]) as f:
            pred = json.load(f)
        mood = pred.get('global_mood', '')
        print(f"\n=== 🔮 消息预判 | 外盘情绪: {mood} ===")
        for p in pred.get('predictions', [])[:5]:
            sectors = ', '.join(p.get('sectors', []))
            print(f"  [{p.get('source', '')}] {p.get('narrative', '')} → {sectors} (信心:{p.get('confidence', 0)})")


def cmd_kline(ts_code):
    """查询K线数据"""
    import tushare as ts

    with open('config.json') as f:
        cfg = json.load(f)
    ts.set_token(cfg['tushare_token'])
    pro = ts.pro_api()

    # 指数用 index_daily，股票用 daily
    if (ts_code.endswith('.SH') and ts_code[:3] in ('000', '880', '899')) or \
       (ts_code.endswith('.SZ') and ts_code[:3] in ('399',)):
        df = pro.index_daily(ts_code=ts_code, limit=20)
    else:
        df = pro.daily(ts_code=ts_code, limit=20)
    if df is None or len(df) == 0:
        print(f"❌ 无K线数据: {ts_code}")
        return

    print(f"=== K线(近20日) {ts_code} ===")
    for _, r in df.iterrows():
        print(f"{r['trade_date']} O:{r['open']:.2f} H:{r['high']:.2f} L:{r['low']:.2f} C:{r['close']:.2f} {r['pct_chg']:+.2f}% V:{r['vol']:.0f}")


def cmd_vision(ts_code):
    """K线视觉读盘 (Gemini Vision)"""
    try:
        from yoga_vision_analyst import analyze_single_smart
        print(f"=== 👁️ K线视觉读盘 {ts_code} ===")
        analysis = analyze_single_smart(ts_code)
        if analysis:
            print(analysis)
        else:
            print(f"⚠️ 视觉分析暂不可用，回退文本K线")
            cmd_kline(ts_code)
    except Exception as e:
        print(f"⚠️ 视觉模块异常({e})，回退文本K线")
        cmd_kline(ts_code)


def cmd_all(codes):
    """全量查询"""
    cmd_quote(codes)
    print()
    cmd_regime()
    print()
    cmd_position()
    print()
    cmd_news()


# ══════════════════════════════════════════════════════════════
# Phase 1: 只读查询扩展 (L1)
# ══════════════════════════════════════════════════════════════

def cmd_top10():
    """Top10 候选股"""
    state_path = os.path.join(TRACK_PATH, 'yoga_state.json')
    if not os.path.exists(state_path):
        print("⚠️ yoga_state.json 不存在")
        return
    with open(state_path) as f:
        state = json.load(f)
    top10 = state.get('top10', [])
    print(f"=== 📋 Top10 候选股 ({state.get('date','')}) ===")
    if not top10:
        print("暂无候选")
        return
    for i, s in enumerate(top10[:10], 1):
        print(f"  {i}. {s.get('name','?')} ({s.get('ts_code','')}) 评分:{s.get('inst_score',0):.0f} 来源:{s.get('source','')}")


def cmd_predict_stats():
    """预测准确率统计"""
    try:
        from yoga_prediction_tracker import get_prediction_stats
        stats = get_prediction_stats()
        print("=== 📊 预测准确率统计 ===")
        print(stats if stats else "暂无预测记录")
    except Exception as e:
        print(f"⚠️ 预测统计暂不可用: {e}")


def cmd_predict_history():
    """最近预测记录"""
    pred_dir = os.path.join(TRACK_PATH, 'predictions')
    if not os.path.exists(pred_dir):
        print("暂无预测记录")
        return
    files = sorted(glob.glob(os.path.join(pred_dir, 'pred_*.json')))[-10:]
    if not files:
        print("暂无预测记录")
        return
    print(f"=== 🔮 最近 {len(files)} 条预测 ===")
    for f in files:
        try:
            d = json.load(open(f))
            ts = d.get('ts_code', '?')
            name = d.get('name', '?')
            direction = d.get('direction', '?')
            target = d.get('target_price', '?')
            date = d.get('date', '?')
            verified = '✅' if d.get('verified') else '⏳'
            print(f"  {verified} {date} {name}({ts}) {direction} 目标:{target}")
        except:
            pass


def cmd_alerts():
    """最近告警记录"""
    events_path = os.path.join(TRACK_PATH, 'copilot_events.jsonl')
    if not os.path.exists(events_path) or os.path.getsize(events_path) == 0:
        print("暂无告警记录")
        return
    lines = open(events_path).readlines()[-10:]
    print(f"=== 🚨 最近 {len(lines)} 条告警 ===")
    for line in lines:
        try:
            e = json.loads(line.strip())
            t = e.get('time', '?')
            tp = e.get('type', '?')
            msg = e.get('message', '')[:80]
            print(f"  [{t}] {tp}: {msg}")
        except:
            pass


def cmd_system_status():
    """系统健康状态"""
    import subprocess
    print("=== 🖥️ YOGA 系统状态 ===")
    # 检查关键进程
    checks = [
        ('relay_server', 'relay_server'),
        ('yoga_scheduler', 'yoga_scheduler'),
        ('hermes', 'hermes'),
    ]
    for name, keyword in checks:
        try:
            r = subprocess.run(['pgrep', '-fl', keyword], capture_output=True, text=True, timeout=5)
            status = '🟢 运行中' if r.returncode == 0 else '🔴 未运行'
        except:
            status = '⚠️ 检查失败'
        print(f"  {name}: {status}")
    # 数据文件时效
    critical_files = [
        ('yoga_state.json', os.path.join(TRACK_PATH, 'yoga_state.json')),
        ('positions.json', os.path.join(TRACK_PATH, 'positions.json')),
        ('regime_today.json', os.path.join(TRACK_PATH, 'regime_today.json')),
    ]
    print("  --- 数据文件 ---")
    for name, path in critical_files:
        if os.path.exists(path):
            mtime = datetime.fromtimestamp(os.path.getmtime(path))
            age = (datetime.now() - mtime).total_seconds() / 3600
            fresh = '🟢' if age < 2 else '🟡' if age < 12 else '🔴'
            print(f"  {fresh} {name}: {mtime.strftime('%H:%M')} ({age:.1f}h前)")
        else:
            print(f"  🔴 {name}: 不存在")


# ══════════════════════════════════════════════════════════════
# Phase 2: 触发任务 (L2)
# ══════════════════════════════════════════════════════════════

def cmd_run_summary():
    """立即生成盯盘摘要"""
    print("=== 🤖 触发盯盘摘要 ===")
    try:
        from yoga_copilot_push import run_intraday_summary
        run_intraday_summary()
        print("✅ 盯盘摘要已推送")
    except Exception as e:
        print(f"❌ 失败: {e}")


def cmd_run_review():
    """立即生成收盘复盘"""
    print("=== 🤖 触发收盘复盘 ===")
    try:
        from yoga_copilot_push import run_evening_review
        run_evening_review()
        print("✅ 收盘复盘已推送")
    except Exception as e:
        print(f"❌ 失败: {e}")


def cmd_run_verify():
    """立即验证预测"""
    print("=== 📊 触发预测验证 ===")
    try:
        from yoga_prediction_tracker import verify_predictions
        result = verify_predictions()
        print(f"✅ 预测验证完成: {result}")
    except Exception as e:
        print(f"❌ 失败: {e}")


def cmd_run_scan():
    """立即扫描选股"""
    print("=== 🔍 触发选股扫描 ===")
    try:
        from yoga_engine_intel import run_hunter_cycle
        run_hunter_cycle()
        print("✅ 选股扫描完成")
    except Exception as e:
        print(f"❌ 失败: {e}")


def cmd_run_news():
    """立即抓取新闻"""
    print("=== 📰 触发新闻抓取 ===")
    try:
        from yoga_engine_intel import run_overnight_news
        run_overnight_news()
        print("✅ 新闻抓取完成")
    except Exception as e:
        print(f"❌ 失败: {e}")


def cmd_run_memory():
    """Hermes 记忆蒸馏（对话历史→情景记忆→语义记忆）"""
    print("=== 🧠 触发记忆蒸馏 ===")
    try:
        from yoga_hermes import run_daily_hermes
        run_daily_hermes()
        print("✅ 记忆蒸馏完成")
    except Exception as e:
        print(f"❌ 失败: {e}")


def cmd_run_kpl_archive():
    """开盘啦数据归档"""
    print("=== 📦 触发 KPL 数据归档 ===")
    # 先清理僵死 PID
    pid_file = os.path.join(BASE, '.kpl_collector.pid')
    if os.path.exists(pid_file):
        try:
            old_pid = int(open(pid_file).read().strip())
            import signal
            os.kill(old_pid, 0)
        except (ProcessLookupError, ValueError, OSError):
            os.remove(pid_file)
            print("  🧹 清理僵死 PID 文件")
    try:
        from yoga_engine_intel import run_kpl_archive
        run_kpl_archive()
        print("✅ KPL 归档完成")
    except Exception as e:
        print(f"❌ 失败: {e}")


def cmd_record_pred(code, name, price, prediction_text):
    """记录一次三概率预测到飞轮（Hermes 调用）"""
    print(f"=== 📝 记录预测: {name}({code}) ===")
    try:
        from yoga_prediction_tracker import record_prediction
        stock_data = {'code': code, 'name': name, 'price': float(price)}
        result = record_prediction(stock_data, prediction_text)
        if result:
            print(f"✅ 预测已记录: {result['id']}")
        else:
            print("⚠️ 记录失败（数据不完整）")
    except Exception as e:
        print(f"❌ 失败: {e}")


def cmd_run_snapshot():
    """立即执行每日状态快照"""
    print("=== 📸 触发状态快照 ===")
    try:
        from yoga_engine_intel import run_state_snapshot
        run_state_snapshot()
        print("✅ 快照完成")
    except Exception as e:
        print(f"❌ 失败: {e}")


# ══════════════════════════════════════════════════════════════
# Phase 3: 仓位操作 (L3 — 需确认)
# ══════════════════════════════════════════════════════════════

def _sync_positions_to_state():
    """[V21.1-FIX] 持仓变更后自动同步到 yoga_state.json
    解决: cmd_add/delete 只写 positions.json，Sentry 从 yoga_state 读取导致不联动
    """
    try:
        state_path = os.path.join(TRACK_PATH, 'yoga_state.json')
        pos_path = os.path.join(TRACK_PATH, 'positions.json')
        if not os.path.exists(state_path) or not os.path.exists(pos_path):
            return
        with open(state_path) as f:
            state = json.load(f)
        with open(pos_path) as f:
            pos = json.load(f)
        state['positions'] = [
            {
                'ts_code': p['ts_code'],
                'name': p['name'],
                'buy_price': p.get('buy_price', 0),
                'stop_loss': p.get('stop_loss', 0),
                'target': p.get('target', 0),
                'shares': p.get('shares', 0),
                'source': 'positions.json',
            }
            for p in pos.get('positions', [])
        ]
        state['updated_at'] = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
        with open(state_path, 'w') as f:
            json.dump(state, f, ensure_ascii=False, indent=2)
        print("🔄 Sentry 持仓已同步")
    except Exception as e:
        print(f"⚠️ 持仓同步失败(不影响主操作): {e}")

def _parse_add_args(raw_text: str) -> dict:
    """解析自然语言加仓参数
    支持格式:
      '建仓200股 成本46.874'
      '加仓100股 成本45.5 止损44.0'
      '200股 成本46.874'
      '19.2 18.5'  (兼容旧格式: 买入价 止损)
    """
    import re
    result = {'shares': 0, 'cost': 0, 'stop_loss': 0, 'action': '建仓'}

    # 动作词
    if '加仓' in raw_text:
        result['action'] = '加仓'

    # 股数: 200股 / 建仓200股
    m = re.search(r'(\d+)\s*股', raw_text)
    if m:
        result['shares'] = int(m.group(1))

    # 成本价: 成本46.874 / 成本价46.874 / 均价46.874
    m = re.search(r'(?:成本价?|均价|买入)\s*(\d+\.?\d*)', raw_text)
    if m:
        result['cost'] = float(m.group(1))

    # 止损: 止损45.0 / 止损价45.0
    m = re.search(r'止损价?\s*(\d+\.?\d*)', raw_text)
    if m:
        result['stop_loss'] = float(m.group(1))

    # 目标: 目标50.0 / 目标价50.0
    m = re.search(r'目标价?\s*(\d+\.?\d*)', raw_text)
    if m:
        result['target'] = float(m.group(1))

    # 兼容旧格式: add 000962 19.2 18.5
    if not result['cost']:
        nums = re.findall(r'\d+\.?\d*', raw_text)
        # 过滤掉已匹配的股数
        nums = [float(n) for n in nums if float(n) != result['shares']]
        if nums:
            result['cost'] = nums[0]
            if len(nums) > 1:
                result['stop_loss'] = nums[1]

    return result


def _get_stock_name(ts_code: str) -> str:
    """查询股票名称"""
    try:
        from jaeger_core import relay_post
        code = ts_code.split('.')[0]
        r = relay_post('/api/snapshot/batch', {'codes': [code]}, module='Query')
        if r and r.get('data'):
            return r['data'][0].get('name', ts_code)
    except Exception:
        pass
    return ts_code


def cmd_add(ts_code, raw_text):
    """加仓（支持自然语言参数）
    用法: add 000962 建仓200股 成本46.874 [止损45.0]
    """
    params = _parse_add_args(raw_text)
    cost = params['cost']
    shares = params['shares']
    stop_loss = params['stop_loss']
    action = params['action']

    if not cost:
        print("❌ 未识别到成本价。用法: add 000962 建仓200股 成本46.874")
        return

    if not stop_loss:
        stop_loss = round(cost * 0.98, 2)  # 默认 -2%

    target = params.get('target', round(cost * 1.05, 2))  # 默认 +5%

    pos_path = os.path.join(TRACK_PATH, 'positions.json')
    pos = json.load(open(pos_path)) if os.path.exists(pos_path) else {'positions': [], 'watch_list': [], 'closed_positions': []}

    # 检查是否已持仓
    for p in pos['positions']:
        if p['ts_code'] == ts_code:
            old_shares = p.get('shares', 0)
            old_cost = p.get('buy_price', 0)
            if action == '加仓' and old_shares > 0 and shares > 0:
                # 合并计算均价
                total_shares = old_shares + shares
                avg_cost = round((old_cost * old_shares + cost * shares) / total_shares, 3)
                p['shares'] = total_shares
                p['buy_price'] = avg_cost
                p['stop_loss'] = stop_loss
                p['target'] = target
                p['last_update'] = datetime.now().strftime('%Y-%m-%d %H:%M')
                with open(pos_path, 'w') as f:
                    json.dump(pos, f, ensure_ascii=False, indent=2)
                print(f"✅ 加仓成功 {p['name']}({ts_code})")
                print(f"   原: {old_shares}股 均价{old_cost}")
                print(f"   加: {shares}股 成本{cost}")
                print(f"   合并: {total_shares}股 均价{avg_cost} 止损{stop_loss} 目标{target}")
                _sync_positions_to_state()
                return
            else:
                print(f"⚠️ {ts_code} 已在持仓中（{old_shares}股 均价{old_cost}）")
                return

    # 新建仓
    name = _get_stock_name(ts_code)
    new_pos = {
        'ts_code': ts_code,
        'name': name,
        'shares': shares,
        'buy_price': cost,
        'stop_loss': stop_loss,
        'target': target,
        'add_time': datetime.now().strftime('%Y-%m-%d %H:%M'),
        'source': 'hermes'
    }
    pos['positions'].append(new_pos)
    with open(pos_path, 'w') as f:
        json.dump(pos, f, ensure_ascii=False, indent=2)
    shares_str = f" {shares}股" if shares else ""
    print(f"✅ {action}成功 {name}({ts_code}){shares_str}")
    print(f"   成本:{cost} 止损:{stop_loss} 目标:{target}")
    _sync_positions_to_state()


def cmd_delete(ts_code):
    """清仓"""
    pos_path = os.path.join(TRACK_PATH, 'positions.json')
    if not os.path.exists(pos_path):
        print("⚠️ 无持仓数据")
        return
    pos = json.load(open(pos_path))
    found = None
    for i, p in enumerate(pos['positions']):
        if p['ts_code'] == ts_code:
            found = i
            break
    if found is None:
        print(f"⚠️ {ts_code} 不在持仓中")
        return
    removed = pos['positions'].pop(found)
    removed['close_time'] = datetime.now().strftime('%Y-%m-%d %H:%M')
    pos.setdefault('closed_positions', []).append(removed)
    with open(pos_path, 'w') as f:
        json.dump(pos, f, ensure_ascii=False, indent=2)
    print(f"✅ 已清仓 {removed['name']}({ts_code})")
    _sync_positions_to_state()


def cmd_set_stop(ts_code, price):
    """修改止损价"""
    pos_path = os.path.join(TRACK_PATH, 'positions.json')
    if not os.path.exists(pos_path):
        print("⚠️ 无持仓数据")
        return
    pos = json.load(open(pos_path))
    for p in pos['positions']:
        if p['ts_code'] == ts_code:
            old = p.get('stop_loss', '?')
            p['stop_loss'] = float(price)
            with open(pos_path, 'w') as f:
                json.dump(pos, f, ensure_ascii=False, indent=2)
            print(f"✅ {p['name']}({ts_code}) 止损: {old} → {price}")
            _sync_positions_to_state()
            return
    print(f"⚠️ {ts_code} 不在持仓中")


def code_to_ts(code):
    """sz002625 → 002625.SZ, sh601398 → 601398.SH
    同时纠正错误后缀：603202.SZ → 603202.SH (6开头是上海)
    """
    code = code.strip()
    # 已经是 ts_code 格式 → 检查后缀是否正确
    if '.' in code:
        num, suffix = code.split('.', 1)
        suffix = suffix.upper()
        if len(num) == 6 and num.isdigit() and num not in ('000001',):
            correct_suffix = 'SH' if num[0] == '6' else 'SZ'
            if suffix != correct_suffix:
                return f"{num}.{correct_suffix}"
        return f"{num}.{suffix}"
    code = code.lower()
    if code.startswith('sz') or code.startswith('sh'):
        num = code[2:]
        if len(num) == 6 and num.isdigit():
            # 用 _fix_market_prefix 纠正
            fixed = _fix_market_prefix(code)
            prefix = fixed[:2].upper()
            return f"{fixed[2:]}.{prefix}"
        return code
    # 纯数字：0/3开头深圳，6开头上海
    if len(code) == 6 and code.isdigit():
        if code[0] == '6':
            return f"{code}.SH"
        elif code[0] in ('0', '3'):
            return f"{code}.SZ"
    return code


def main():
    if len(sys.argv) < 2:
        print(__doc__)
        sys.exit(0)

    cmd = sys.argv[1].lower()

    if cmd == 'quote':
        codes = sys.argv[2:] if len(sys.argv) > 2 else []
        if not codes:
            print("用法: yoga_query.py quote sz002625")
            return
        cmd_quote(codes)

    elif cmd == 'position':
        cmd_position()

    elif cmd == 'regime':
        cmd_regime()

    elif cmd == 'news':
        cmd_news()

    elif cmd == 'kline':
        if len(sys.argv) < 3:
            print("用法: yoga_query.py kline 002625.SZ")
            return
        ts_code = code_to_ts(sys.argv[2])
        cmd_kline(ts_code)

    elif cmd == 'vision':
        if len(sys.argv) < 3:
            print("用法: yoga_query.py vision 002625.SZ")
            return
        ts_code = code_to_ts(sys.argv[2])
        cmd_vision(ts_code)

    elif cmd == 'all':
        codes = sys.argv[2:] if len(sys.argv) > 2 else []
        if not codes:
            print("用法: yoga_query.py all sz002625")
            return
        cmd_all(codes)

    # Phase 1: 只读查询
    elif cmd == 'top10':
        cmd_top10()
    elif cmd == 'predict-stats':
        cmd_predict_stats()
    elif cmd == 'predict-history':
        cmd_predict_history()
    elif cmd == 'alerts':
        cmd_alerts()
    elif cmd == 'system-status':
        cmd_system_status()

    # Phase 2: 触发任务
    elif cmd == 'run-summary':
        cmd_run_summary()
    elif cmd == 'run-review':
        cmd_run_review()
    elif cmd == 'run-scan':
        cmd_run_scan()
    elif cmd == 'run-verify':
        cmd_run_verify()
    elif cmd == 'run-news':
        cmd_run_news()
    elif cmd == 'run-memory':
        cmd_run_memory()
    elif cmd == 'run-kpl-archive':
        cmd_run_kpl_archive()
    elif cmd == 'record-pred':
        # 用法: yoga_query.py record-pred 300265 通光线缆 18.77 "预测文本..."
        if len(sys.argv) < 6:
            print("用法: yoga_query.py record-pred <代码> <名称> <现价> <预测文本>")
            return
        cmd_record_pred(sys.argv[2], sys.argv[3], sys.argv[4], ' '.join(sys.argv[5:]))
    elif cmd == 'run-snapshot':
        cmd_run_snapshot()

    # Phase 3: 仓位操作
    elif cmd == 'add':
        if len(sys.argv) < 4:
            print("用法: yoga_query.py add 000962 建仓200股 成本46.874 [止损45.0]")
            print("  或: yoga_query.py add 000962 19.2 [18.5]  (兼容旧格式)")
            return
        ts_code = code_to_ts(sys.argv[2])
        raw_text = ' '.join(sys.argv[3:])
        cmd_add(ts_code, raw_text)
    elif cmd == 'delete':
        if len(sys.argv) < 3:
            print("用法: yoga_query.py delete 002625.SZ")
            return
        cmd_delete(code_to_ts(sys.argv[2]))
    elif cmd == 'set-stop':
        if len(sys.argv) < 4:
            print("用法: yoga_query.py set-stop 002625.SZ 18.0")
            return
        cmd_set_stop(code_to_ts(sys.argv[2]), sys.argv[3])

    else:
        if cmd[0].isdigit() or cmd.startswith('sz') or cmd.startswith('sh'):
            codes = [cmd] + sys.argv[2:]
            cmd_all(codes)
        else:
            print(f"❌ 未知命令: {cmd}")
            print(__doc__)


if __name__ == '__main__':
    main()
