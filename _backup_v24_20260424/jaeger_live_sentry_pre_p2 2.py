#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
YOGA AI Live Sentry Trader V3（三层异动检测·实盘狙击手）
=================================================
常驻守护进程，10秒级高频监控持仓+当日BUY标的，
结合 KPL L2实时成交价 + KPL红球大单微观流速 + AI大模型推理,
在异动发生时推送顶级的操盘战术指令。

数据源:
  - KPL get_l2_big_orders(): 获取L2逐笔成交价格（主路径实时股价）
  - KPL get_red_ball(): 获取 L2 微观的主动/被动 资金流速
  - KPL get_emotion_metrics(): 获取大盘级涨跌停/封板率指标
  - Tushare realtime_quote(): 兜底实时行情（新浪/东财公开数据）
  - yoga_state.json: regime 宏观判定 + positions 持仓 + top10 BUY 标的
  - auction_judge_YYYYMMDD.json: 竞价裁决中"✅可操作"的当日突击目标

触发体系:
  🔴 下行触发: 瀑布杀(大单暴力流出) / 破止损 / 高位兑现跳水
  🟢 上行触发: 逼近目标价 / 资金凶猛灌入 / 直线涨停
"""

import os
import sys
import json
import time
import datetime
import traceback
from collections import deque
from concurrent.futures import ThreadPoolExecutor, as_completed
import logging

# ─── 路径 ───
BASE_DIR = '/Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base'
sys.path.insert(0, BASE_DIR)

import jaeger_core
from kaipanla_client import KaipanlaClient
from yoga_ai_integration import call_yoga_ai  # 导入YOGA AI

# ─── 日志（stdout + 文件双写） ───
LOG_FILE = os.path.join(BASE_DIR, 'logs', 'sentry.log')
os.makedirs(os.path.dirname(LOG_FILE), exist_ok=True)

logger = logging.getLogger('Sentry')
logger.setLevel(logging.INFO)
fmt = logging.Formatter('%(asctime)s [%(levelname)s] %(message)s')

fh = logging.FileHandler(LOG_FILE, encoding='utf-8')
fh.setFormatter(fmt)
logger.addHandler(fh)

sh = logging.StreamHandler()
sh.setFormatter(fmt)
logger.addHandler(sh)

# ─── 常量 ───
TRACK_DIR = os.path.join(BASE_DIR, 'track')
STATE_FILE = os.path.join(TRACK_DIR, 'yoga_state.json')
TUSHARE_TOKEN = None   # 延迟初始化

ALERT_COOLDOWN = {}          # {ts_code: last_alert_timestamp}
COOLDOWN_SECONDS = 1800      # 30 分钟冷却

# ─── Tushare 实时行情（兜底用） ───
_ts_api = None

def _init_tushare():
    global _ts_api, TUSHARE_TOKEN
    if _ts_api:
        return _ts_api
    try:
        import tushare as ts
        cfg = json.load(open(os.path.join(BASE_DIR, 'config.json')))
        TUSHARE_TOKEN = cfg.get('tushare_token', '')
        ts.set_token(TUSHARE_TOKEN)
        _ts_api = ts
        return _ts_api
    except Exception as e:
        logger.error(f"Tushare 初始化失败: {e}")
        return None


def fetch_realtime_price(ts_code: str, kpl_client=None) -> dict:
    """
    获取实时股价（双保险）：
      主路径: KPL get_l2_big_orders() — L2逐笔成交数据，最新一笔的 row[4] 就是实时价格
      兜底:   Tushare realtime_quote() — 新浪/东财公开行情
    """
    query_code = ts_code.split('.')[0]
    result = {}

    # ─── 主路径: KPL L2 大单（最近一笔成交价） ───
    if kpl_client:
        try:
            l2 = kpl_client.get_l2_big_orders(query_code, top=1)
            if l2 and 'List' in l2 and len(l2['List']) > 0:
                latest = l2['List'][0]
                # L2 字段: [方向, 时间戳, 手数, 金额, 价格, 时间]
                price = float(latest[4])
                if price > 0:
                    result['price'] = price
                    result['source'] = 'KPL_L2'
        except Exception as e:
            logger.debug(f"KPL L2 价格获取失败: {e}")

    # ─── 兜底: Tushare 实时行情 ───
    if not result.get('price'):
        ts_mod = _init_tushare()
        if ts_mod:
            try:
                df = ts_mod.realtime_quote(ts_code=ts_code)
                if df is not None and len(df) > 0:
                    row = df.iloc[0]
                    price = float(row.get('PRICE', 0))
                    if price > 0:
                        result['price'] = price
                        result['pre_close'] = float(row.get('PRE_CLOSE', 0))
                        result['open'] = float(row.get('OPEN', 0))
                        result['high'] = float(row.get('HIGH', 0))
                        result['low'] = float(row.get('LOW', 0))
                        result['source'] = 'Tushare'
            except Exception as e:
                logger.warning(f"Tushare realtime {ts_code} 失败: {e}")

    # ─── 补全昨收和涨跌幅（如果 KPL 主路径拿到了价格但缺少昨收） ───
    if result.get('price') and not result.get('pre_close'):
        # 从 yoga_state 或 auction_judge 读取昨收
        try:
            if os.path.exists(STATE_FILE):
                with open(STATE_FILE, 'r', encoding='utf-8') as f:
                    state = json.load(f)
                for pos in state.get('positions', []):
                    if pos.get('ts_code') == ts_code:
                        # 用开盘价近似昨收（盘中）
                        pass
            # 如果拿不到 pre_close，用 Tushare 补一次
            ts_mod = _init_tushare()
            if ts_mod and not result.get('pre_close'):
                df = ts_mod.realtime_quote(ts_code=ts_code)
                if df is not None and len(df) > 0:
                    result['pre_close'] = float(df.iloc[0].get('PRE_CLOSE', 0))
                    result['open'] = float(df.iloc[0].get('OPEN', 0))
                    result['high'] = float(df.iloc[0].get('HIGH', 0))
                    result['low'] = float(df.iloc[0].get('LOW', 0))
        except Exception:
            pass

    # 计算涨跌幅
    if result.get('price') and result.get('pre_close') and result['pre_close'] > 0:
        result['pct_chg'] = round((result['price'] - result['pre_close']) / result['pre_close'] * 100, 2)
    else:
        result['pct_chg'] = 0

    return result



# ═══════════════════════════════════════════
#  PositionManager: 攻防一体仓位聚合器
# ═══════════════════════════════════════════

class PositionManager:
    """
    合并三路来源的监控标的：
      1. yoga_state.json → positions     (底仓防守 🛡️)
      2. yoga_state.json → top10 全量    (BUY=进攻⚔️, WATCH/其他=观察👁️)
      3. auction_judge_YYYYMMDD.json → verdict="✅可操作" (竞价裁决突击仓)

    [V17.4] 修复: top10全量映射，增删top10即时反映到实时监控
    """
    def __init__(self):
        self.targets = {}
        self._last_refresh = 0

    def refresh(self):
        now = time.time()
        if now - self._last_refresh < 60:    # 每分钟刷新一次
            return self.targets

        new_targets = {}
        today_str = datetime.datetime.now().strftime('%Y%m%d')

        # ─── 来源1: 底仓防守 (positions) ───
        try:
            if os.path.exists(STATE_FILE):
                with open(STATE_FILE, 'r', encoding='utf-8') as f:
                    state = json.load(f)
                for pos in state.get('positions', []):
                    ts_code = pos.get('ts_code')
                    if ts_code:
                        new_targets[ts_code] = {
                            'name': pos.get('name', ts_code),
                            'cost': pos.get('buy_price', 0.0),
                            'target': pos.get('target', 0.0),
                            'stop_loss': pos.get('stop_loss', 0.0),
                            'is_attack': False,
                        }

                # ─── 来源2: top10 全量纳入监控 (V17.4 修复) ───
                for item in state.get('top10', []):
                    ts_code = item.get('ts_code')
                    if not ts_code or ts_code in new_targets:
                        continue
                    brain_action = item.get('brain_action', 'WATCH')
                    entry_zone = item.get('entry_zone', [0, 0])
                    ref_price = entry_zone[0] if entry_zone else 0

                    if brain_action == 'BUY':
                        # BUY → 进攻仓: 完整的止盈止损触发
                        new_targets[ts_code] = {
                            'name': item.get('name', ts_code),
                            'cost': ref_price,
                            'target': ref_price * 1.10 if ref_price else 0,
                            'stop_loss': item.get('stop_loss', ref_price * 0.95 if ref_price else 0),
                            'is_attack': True,
                            'brain_action': 'BUY',
                        }
                    else:
                        # WATCH/REJECT/其他 → 观察模式: 异动检测但不触发止盈止损
                        new_targets[ts_code] = {
                            'name': item.get('name', ts_code),
                            'cost': ref_price,
                            'target': 0,        # 不设目标价，不触发止盈
                            'stop_loss': 0,      # 不设止损，不触发破位告警
                            'is_attack': False,
                            'brain_action': brain_action,
                        }
        except Exception as e:
            logger.error(f"读取 yoga_state.json 失败: {e}")

        # ─── 来源3: 竞价裁决突击 (auction_judge) ───
        auction_file = os.path.join(TRACK_DIR, f'auction_judge_{today_str}.json')
        try:
            if os.path.exists(auction_file):
                with open(auction_file, 'r', encoding='utf-8') as f:
                    data = json.load(f)
                if data.get('date') == today_str:
                    for item in data.get('results', []):
                        verdict = item.get('verdict', '')
                        if '可操作' in verdict:
                            code = item.get('code', '')
                            # 推断 ts_code (600xxx→SH, 其他→SZ)
                            if code.startswith('6'):
                                ts_code = f"{code}.SH"
                            else:
                                ts_code = f"{code}.SZ"
                            if ts_code not in new_targets:
                                new_targets[ts_code] = {
                                    'name': item.get('name', code),
                                    'cost': 0,   # 竞价仓无成本锚点，后续用实时价填充
                                    'target': 0,
                                    'stop_loss': 0,
                                    'is_attack': True,
                                }
        except Exception as e:
            logger.error(f"读取 auction_judge 失败: {e}")

        self.targets = new_targets
        self._last_refresh = now
        if new_targets:
            icons = []
            for v in new_targets.values():
                ba = v.get('brain_action', '')
                if v.get('is_attack') and ba == 'BUY':
                    icons.append(f"{v['name']}(⚔️)")
                elif not ba:  # positions没有brain_action → 持仓防守
                    icons.append(f"{v['name']}(🛡️)")
                else:  # WATCH/REJECT → 观察
                    icons.append(f"{v['name']}(👁️)")
            logger.info(f"监控标的刷新({len(new_targets)}只): {', '.join(icons)}")
        return self.targets


# ═══════════════════════════════════════════
#  MicroFlowTracker: 微观资金流速跟踪器
# ═══════════════════════════════════════════

class MicroFlowTracker:
    """
    维护每只股票近 5 分钟的资金流速滑窗（多时间窗口）
    输出 1分钟/3分钟/5分钟 的加速度矩阵，供 AI 解剖对倒/洗盘/出货
    """
    def __init__(self):
        self.flow_history = {}     # ts_code -> deque of frames
        self.price_history = {}    # ts_code -> deque of prices
        self.window_size = 30      # 30 × 10s = 5 minutes（覆盖全部三个窗口）

    def update(self, ts_code: str, redball_data: dict, realtime: dict):
        """记录一帧快照"""
        if ts_code not in self.flow_history:
            self.flow_history[ts_code] = deque(maxlen=self.window_size)
            self.price_history[ts_code] = deque(maxlen=self.window_size)

        frame = {
            'time': time.time(),
            'price': realtime.get('price', 0),
            'pct_chg': realtime.get('pct_chg', 0),
            'active_buy': redball_data.get('activeBuy', 0) if redball_data else 0,
            'active_sell': redball_data.get('ActiveSell', 0) if redball_data else 0,  # 负数
            'passive_buy': redball_data.get('passiveBuy', 0) if redball_data else 0,
            'passive_sell': redball_data.get('PassiveSell', 0) if redball_data else 0,
            'net_money': (
                (redball_data.get('activeBuy', 0) + redball_data.get('ActiveSell', 0)
                 + redball_data.get('passiveBuy', 0) + redball_data.get('PassiveSell', 0))
                if redball_data else 0
            ),
        }
        self.flow_history[ts_code].append(frame)
        self.price_history[ts_code].append(frame['price'])

    def _calc_delta(self, q, n_frames: int) -> dict:
        """从 deque 尾部取 n_frames 帧计算 delta"""
        if not q or len(q) < 2:
            return {}
        idx = max(0, len(q) - n_frames)
        first, last = q[idx], q[-1]
        dt = last['time'] - first['time']
        if dt < 5:
            return {}

        money_delta = last['net_money'] - first['net_money']
        sell_delta = last['active_sell'] - first['active_sell']
        buy_delta = last['active_buy'] - first['active_buy']
        passive_buy_delta = last.get('passive_buy', 0) - first.get('passive_buy', 0)
        price_delta_pct = ((last['price'] - first['price']) / first['price'] * 100
                           if first['price'] > 0 else 0)
        total_activity = abs(sell_delta) + abs(buy_delta) + 1
        active_sell_ratio = abs(sell_delta) / total_activity

        return {
            'money_delta': money_delta,
            'sell_delta': sell_delta,
            'buy_delta': buy_delta,
            'passive_buy_delta': passive_buy_delta,
            'price_delta_pct': price_delta_pct,
            'active_sell_ratio': active_sell_ratio,
            'duration_sec': dt,
            'current_price': last['price'],
            'current_pct': last['pct_chg'],
        }

    def get_window_delta(self, ts_code: str) -> dict:
        """返回 3 分钟（主触发窗口）的 delta"""
        q = self.flow_history.get(ts_code)
        return self._calc_delta(q, 18)  # 18 × 10s = 3min

    def get_multi_window(self, ts_code: str) -> dict:
        """返回多时间窗口 L2 微观流速矩阵（供 AI Prompt 注入）"""
        q = self.flow_history.get(ts_code)
        if not q or len(q) < 3:
            return {}
        w1 = self._calc_delta(q, 6)    # 6 × 10s = 1min
        w3 = self._calc_delta(q, 18)   # 18 × 10s = 3min
        w5 = self._calc_delta(q, 30)   # 30 × 10s = 5min
        return {'1min': w1, '3min': w3, '5min': w5}

    def format_flow_report(self, ts_code: str) -> str:
        """生成人类可读的多窗口流速报告，直接注入 AI Prompt"""
        mw = self.get_multi_window(ts_code)
        if not mw:
            return '（L2数据积累中，暂无流速分析）'
        lines = []
        for label, w in [('1分钟', mw.get('1min', {})),
                         ('3分钟', mw.get('3min', {})),
                         ('5分钟', mw.get('5min', {}))]:
            if not w:
                continue
            m = w['money_delta']
            direction = '流出' if m < 0 else '流入'
            sell_r = w['active_sell_ratio']
            buy_r = 1 - sell_r
            passive_buy = w.get('passive_buy_delta', 0)
            lines.append(
                f"  {label}: 净{direction} {abs(m)/10000:.0f}万 | "
                f"主动卖{sell_r*100:.0f}% vs 主动买{buy_r*100:.0f}% | "
                f"被动接盘 {abs(passive_buy)/10000:.0f}万 | 价格 {w['price_delta_pct']:+.2f}%")

        # 看穿对倒判断提示
        w3 = mw.get('3min', {})
        if w3:
            sr = w3.get('active_sell_ratio', 0.5)
            pb = abs(w3.get('passive_buy_delta', 0))
            ab = abs(w3.get('buy_delta', 0))
            if sr > 0.65 and pb > ab * 0.8:
                lines.append('  ⚠️ 特征: 单边主动抛压+大量被动接盘 → 疑似真出货')
            elif sr > 0.55 and ab > pb * 1.5:
                lines.append('  💡 特征: 主动砸盘但伴随更大级别主动扫货 → 疑似洗盘')
        return '\n'.join(lines) if lines else '（流速数据不足）'


# ═══════════════════════════════════════════
#  AnomalyDetector: 异动探测器（双向触发）
# ═══════════════════════════════════════════

def check_kpl_radar(target_name: str, kpl_client) -> str:
    """检查 KPL 盘中雷达是否有持仓股的异动事件"""
    try:
        radar = kpl_client.get_radar()
        if radar and 'list' in radar:
            for item in radar['list']:
                if item.get('stock_name') == target_name:
                    status = item.get('status', '')
                    content = item.get('content', '')
                    color = item.get('status_color', 0)  # 1=红色警告
                    if '大减' in status or '急跌' in status or '大卖' in status:
                        return f"🔴 KPL雷达捕获：{status} — {content}"
                    elif '大买' in status or '封涨' in status:
                        return f"🟢 KPL雷达捕获：{status} — {content}"
    except Exception:
        pass
    return None


def check_limit_up_pool(query_code: str, target_name: str, kpl_client, seal_tracker: dict) -> str:
    """
    检查持仓股是否在涨停池中，并追踪封单变化
    seal_tracker: {code: last_seal_money} 缓存封单金额用于计算变化率
    """
    try:
        pool = kpl_client.get_limit_up_pool()
        if pool and 'info' in pool:
            for group in pool['info']:
                if isinstance(group, list):
                    for item in group:
                        if isinstance(item, list) and len(item) > 6:
                            if item[0] == query_code:
                                seal_money = item[6]  # 封单金额
                                last_seal = seal_tracker.get(query_code, seal_money)
                                seal_tracker[query_code] = seal_money
                                # 封单急剧缩减 > 50%
                                if last_seal > 0 and seal_money < last_seal * 0.5:
                                    return (f"🔴 炸板预警！{target_name}涨停封单从"
                                            f"{last_seal/10000:.0f}万骤降至{seal_money/10000:.0f}万，"
                                            f"缩减{(1 - seal_money/last_seal)*100:.0f}%")
                                return None  # 在涨停池中但封单稳定，不触发
    except Exception:
        pass
    # 不在涨停池中，清除缓存
    seal_tracker.pop(query_code, None)
    return None


def get_emotion_phase() -> dict:
    """读取当日情绪阶段"""
    today_str = datetime.datetime.now().strftime('%Y%m%d')
    ep_file = os.path.join(TRACK_DIR, f'emotion_phase_{today_str}.json')
    try:
        if os.path.exists(ep_file):
            with open(ep_file, 'r', encoding='utf-8') as f:
                return json.load(f)
    except Exception:
        pass
    return {}


def detect_anomaly(ts_code: str, target: dict, delta: dict, realtime: dict) -> str:
    """
    检测异动，返回触发原因字符串；无异动返回 None
    """
    if not delta or not realtime:
        return None

    price = delta.get('current_price', 0)
    pct = delta.get('current_pct', 0)
    money = delta.get('money_delta', 0)
    sell_ratio = delta.get('active_sell_ratio', 0)
    price_swing = delta.get('price_delta_pct', 0)

    cost = target.get('cost', 0)
    stop_loss = target.get('stop_loss', 0)
    target_price = target.get('target', 0)

    # ═══ 🔴 下行触发器 ═══

    # T1: 瀑布杀 — 3分钟内净流出 > 2000万 且主动砸盘占比 > 60%
    if money < -20_000_000 and sell_ratio > 0.6:
        return (f"🔴 瀑布杀！3分钟净流出 {abs(money)/10000:.0f}万，"
                f"主动砸盘占比 {sell_ratio*100:.0f}%，股价短线 {price_swing:+.1f}%")

    # T2: 破止损线 — 股价落入止损价的 1% 范围内（仅防守仓）
    if not target.get('is_attack') and stop_loss > 0 and price > 0:
        if price <= stop_loss * 1.01 and price_swing < -0.5:
            return (f"🔴 逼近止损线！当前 {price:.2f} (止损 {stop_loss:.2f})，"
                    f"短线继续下挫 {price_swing:+.1f}%")

    # T3: 高位兑现跳水 — 浮盈超 5% 但 3 分钟内暴力流出 + 股价跳水
    if cost > 0 and price > cost * 1.05:
        if money < -30_000_000 and price_swing < -2.0:
            return (f"🔴 高位兑现!浮盈 {(price/cost-1)*100:.1f}% 急速回撤，"
                    f"3分钟砸出 {abs(money)/10000:.0f}万，跌幅 {price_swing:+.1f}%")

    # ═══ 🟢 上行触发器 ═══

    # T4: 逼近/突破目标价 — V17.2fix: 区分已突破和逼近两种情况
    if target_price > 0 and price > 0:
        if price >= target_price:
            # 已突破目标价
            overshoot = (price / target_price - 1) * 100
            return (f"🟢 已突破目标价！当前 {price:.2f} 已超越目标 {target_price:.2f}"
                    f"(+{overshoot:.1f}%)，涨幅 {pct:+.1f}%，建议止盈锁利")
        elif price >= target_price * 0.98:
            # 逼近目标价(98%~100%)
            remain = (target_price / price - 1) * 100
            return (f"🟢 逼近目标价！当前 {price:.2f} → 目标 {target_price:.2f}"
                    f"(仅差{remain:.1f}%)，涨幅 {pct:+.1f}%，考虑止盈时机")

    # T5: 资金凶猛灌入 — 3分钟内净流入 > 3000万 且主动买入主导
    if money > 30_000_000 and sell_ratio < 0.35:
        return (f"🟢 资金强攻！3分钟净涌入 {money/10000:.0f}万，"
                f"主动买入占比 {(1 - sell_ratio)*100:.0f}%，股价 {price_swing:+.1f}%")

    # T6: 直线涨停/逼近涨停 — 涨幅 > 9%
    if pct >= 9.0:
        return (f"🟢 逼近涨停！当前涨幅 {pct:+.1f}%，价格 {price:.2f}，"
                f"关注封单力度")

    return None


# ═══════════════════════════════════════════
#  AI Trader Brain: 大模型操盘推理
# ═══════════════════════════════════════════

def get_macro_context() -> dict:
    """从 yoga_state.json 和 KPL 获取宏观上下文"""
    ctx = {'regime_type': 'UNKNOWN', 'regime_score': 50, 'kpl_summary': ''}
    try:
        if os.path.exists(STATE_FILE):
            with open(STATE_FILE, 'r', encoding='utf-8') as f:
                state = json.load(f)
            regime = state.get('regime', {})
            ctx['regime_type'] = regime.get('type', 'UNKNOWN')
            ctx['regime_score'] = regime.get('score', 50)
    except Exception:
        pass

    # 实时 KPL 情绪 — V17.2fix: 数据缺失时不显示?
    try:
        kpl = KaipanlaClient()
        emo = kpl.get_emotion_metrics()
        if emo:
            limit_up = emo.get('limit_up') or emo.get('zt_count')      # V17.2fix: 兼容两种字段名
            limit_down = emo.get('limit_down') or emo.get('dt_count')  # V17.2fix: KPL实际返回zt_count/dt_count
            seal_rate = emo.get('seal_rate')
            # 只有三个字段都有效时才拼接完整摘要
            if all(v is not None for v in (limit_up, limit_down, seal_rate)):
                ctx['kpl_summary'] = f"涨停{limit_up}家/跌停{limit_down}家/封板率{seal_rate}%"
            elif seal_rate is not None:
                ctx['kpl_summary'] = f"封板率{seal_rate}%"
            else:
                ctx['kpl_summary'] = "KPL数据获取中"
        else:
            ctx['kpl_summary'] = "KPL数据获取中"
    except Exception:
        ctx['kpl_summary'] = "KPL暂不可用"

    return ctx


def run_ai_reasoning(ts_code: str, target: dict, trigger: str,
                     realtime: dict, macro: dict, flow_tracker=None):
    """调用大模型，生成操盘建议并推送企微（全维度上下文注入）"""

    nature = "⚔️ 今日进攻目标" if target.get('is_attack') else "🛡️ 核心防守底仓"
    price = realtime.get('price', 0)
    pct = realtime.get('pct_chg', 0)

    # ─── 利润计算 ───
    profit_info = ""
    if target.get('cost') and target['cost'] > 0 and price > 0:
        profit_pct = (price / target['cost'] - 1) * 100
        profit_info = f"【当前浮盈】：{profit_pct:+.1f}%"

    # ─── Brain 评级上下文 ───
    brain_ctx = ""
    if target.get('brain_action'):
        brain_ctx = f"\n【Brain AI评级】：此前为当日 {target['brain_action']} 评级"

    # ─── 多时间窗口 L2 微观流速（看穿对倒的关键数据） ───
    flow_report = '（L2数据积累中）'
    if flow_tracker:
        flow_report = flow_tracker.format_flow_report(ts_code)

    # ─── 情绪阶段 ───
    emo_phase = get_emotion_phase()
    emo_desc = emo_phase.get('emotion_phase', '未知')
    emo_note = emo_phase.get('policy_note', '')

    prompt = f"""你是一个冷静、无情、极度理性的A股顶级超短线交易员，你正在主导一笔数十万级别的头寸。
你的铁律：顺势而为，保住本金，锁定利润，绝不幻想。

你正在盯防的标的：【{target['name']} ({ts_code})】
【持仓性质】：{nature}{brain_ctx}
【持仓成本】：{target['cost']:.2f}
【止损红线】：{target['stop_loss']:.2f}
【目标止盈】：{target['target']:.2f}
【当前股价】：{price:.2f} ({pct:+.1f}%)
{profit_info}
【大盘环境】：{macro['regime_type']} (信心指数{macro['regime_score']}/100) {macro['kpl_summary']}
【情绪阶段】：{emo_desc} — {emo_note}

【刚刚爆发的盘面异动】：
{trigger}

【L2微观资金流速（多时间窗口切片）】：
{flow_report}

你的任务：用不超过90个字，给我下达操盘判断。
必须包含：①定性（洗盘/出货/抢筹/假突破？看穿资金流的真实意图）②战术指令（清仓/减仓/加仓/持有观望/挂单止盈？）③一句话逻辑。
禁止写风险提示和免责声明，直接下达战术指令！"""

    logger.info(f"🧠 {ts_code} 召唤 AI 交易员推演...")

    ai_judgment = None
    try:
        # 使用YOGA AI (llama3.2:3b) 替换原有的call_qwen
        ai_judgment = call_yoga_ai(prompt, timeout=12)
    except Exception as e:
        logger.warning(f"call_yoga_ai 失败: {e}")

    if not ai_judgment:
        try:
            # 备用方案：使用原有的AI链
            ai_judgment = jaeger_core.call_ai_chain_fast(prompt, timeout=15, module='AI_Sentry')
        except Exception as e:
            logger.warning(f"call_ai_chain_fast 失败: {e}")

    if not ai_judgment:
        ai_judgment = "⚠️ AI 连接中断，请立刻人工判断！"

    # ─── 构造动态标题（包含触发类型） ───
    is_bearish = trigger.startswith('🔴')
    icon = "🚨" if is_bearish else "📈"
    # 从 trigger 中提取动作关键词
    trigger_head = trigger.split('！')[0].split('!')[0]  # 取感叹号前的标题部分
    trigger_head = trigger_head.replace('🔴 ', '').replace('🟢 ', '').strip()

    verb = "急召" if is_bearish else "捷报"
    title = f"{icon}【YOGA AI 操盘手{verb}】{target['name']} {trigger_head}！"

    body = f"""**{icon}【YOGA AI 操盘手{verb}】{target['name']}({ts_code})**

🎯 **属性**: {nature}
📊 **盘面**: {price:.2f} ({pct:+.1f}%) | 成本 {target['cost']:.2f} | 止损 {target['stop_loss']:.2f} | 目标 {target['target']:.2f}
{profit_info}
🌐 **大盘**: {macro['regime_type']} ({macro['regime_score']}分) {macro['kpl_summary']}
🌪️ **异动**: {trigger}

🧠 **AI 交易员判决**:
「{ai_judgment}」"""


    # ── V24: 判断回测闭环 —— 记录 AI 判断 ──
    try:
        from jaeger_judgement_logger import log_judgement
        log_judgement(
            source='Sentry',
            ts_code=ts_code,
            name=target.get('name', ts_code),
            price=price,
            pct_chg=pct,
            alert_type=trigger.split('！')[0].split('!')[0].replace('🔴 ', '').replace('🟢 ', '').strip()[:20],
            alert_detail=trigger[:200],
            ai_verdict=ai_judgment,
            context={
                'cost': target.get('cost', 0),
                'stop_loss': target.get('stop_loss', 0),
                'target': target.get('target', 0),
                'regime_type': macro.get('regime_type', ''),
                'regime_score': macro.get('regime_score', 0),
            }
        )
    except Exception as _jl_err:
        logger.warning(f'判断记录失败(不影响主流程): {_jl_err}')
    # ── END V24 ──

    try:
        jaeger_core.push_wechat(title, body, module='AI_Sentry')
        logger.info(f"✅ {ts_code} 推送成功")
    except Exception as e:
        logger.error(f"推送失败: {e}")


# ═══════════════════════════════════════════
#  主循环
# ═══════════════════════════════════════════

def is_trading_hours():
    now = datetime.datetime.now()
    wd = now.weekday()
    if wd >= 5:    # 周末
        return False
    t = now.time()
    return ((datetime.time(9, 30) <= t <= datetime.time(11, 30)) or
            (datetime.time(13, 0) <= t <= datetime.time(15, 0)))


def sentry_loop():
    logger.info("═" * 60)
    logger.info("  YOGA AI Sentry Trader V3.1 启动")
    logger.info("═" * 60)

    kpl = KaipanlaClient()
    pos_mgr = PositionManager()
    tracker = MicroFlowTracker()
    seal_tracker = {}    # 涨停封单跟踪缓存 {code: last_seal_money}

    while True:
        try:
            if not is_trading_hours():
                time.sleep(30)
                continue

            time.sleep(10)

            targets = pos_mgr.refresh()
            if not targets:
                continue

            # 获取宏观上下文（每次循环只取一次，供所有标的共享）
            macro = get_macro_context()

            # [V18.0] 并发拉取所有标的实时数据
            def _fetch_one(ts_code_info):
                ts_code, info = ts_code_info
                query_code = ts_code.split('.')[0]
                realtime = fetch_realtime_price(ts_code, kpl_client=kpl)
                redball = kpl.get_red_ball(query_code) if realtime.get('price', 0) > 0 else None
                return ts_code, info, realtime, redball, query_code

            with ThreadPoolExecutor(max_workers=min(8, len(targets))) as pool:
                futures = [pool.submit(_fetch_one, item) for item in targets.items()]
                fetch_results = []
                for f in as_completed(futures):
                    try:
                        fetch_results.append(f.result())
                    except Exception as e:
                        logger.warning(f"并发拉取异常: {e}")

            # 串行处理异动检测+AI推理（保持顺序性）
            for ts_code, info, realtime, redball, query_code in fetch_results:
                try:
                    if not realtime or realtime.get('price', 0) <= 0:
                        continue

                    # V17.4: 任何仓位cost=0时（新建仓/竞价仓），用当日开盘价自动填充
                    if info['cost'] == 0 and realtime.get('open', 0) > 0:
                        info['cost'] = realtime['open']
                        if info.get('target', 0) == 0:
                            info['target'] = realtime['open'] * 1.06
                        if info.get('stop_loss', 0) == 0:
                            info['stop_loss'] = realtime['open'] * 0.97

                    # 更新滑窗
                    tracker.update(ts_code, redball, realtime)

                    # 计算 3 分钟的变化量
                    delta = tracker.get_window_delta(ts_code)

                    # ═══ 三层异动检测（优先级：KPL雷达 > 涨停池 > 数值触发） ═══
                    trigger = None

                    # 5a. KPL 盘中雷达精确匹配（最高优先级）
                    radar_hit = check_kpl_radar(info['name'], kpl)
                    if radar_hit:
                        trigger = radar_hit

                    # 5b. 涨停池封单炸板检测
                    if not trigger:
                        pool_hit = check_limit_up_pool(query_code, info['name'], kpl, seal_tracker)
                        if pool_hit:
                            trigger = pool_hit

                    # 5c. 数值型异动检测（资金流速 + 价格破位）
                    if not trigger:
                        trigger = detect_anomaly(ts_code, info, delta, realtime)

                    if trigger:
                        # 防抖检查
                        last_t = ALERT_COOLDOWN.get(ts_code, 0)
                        if time.time() - last_t < COOLDOWN_SECONDS:
                            remaining = int(COOLDOWN_SECONDS - (time.time() - last_t))
                            logger.info(f"⏳ {ts_code} 命中异动但处于冷却期（剩余 {remaining}秒）")
                            continue

                        # 发动 AI 推理 + 推送
                        run_ai_reasoning(ts_code, info, trigger, realtime, macro,
                                         flow_tracker=tracker)
                        ALERT_COOLDOWN[ts_code] = time.time()

                except Exception as e:
                    logger.warning(f"{ts_code} 处理异常: {e}")

        except Exception as e:
            logger.error(f"Sentry 主循环异常: {traceback.format_exc()}")
            time.sleep(15)




# ============================================================
# V17.2+ KPL 盘中预警事件检测
# ============================================================

_kpl_event_seen = set()  # 去重: {f"{type}_{code}_{time}"}

def check_kpl_events(positions: list, watchlist: list):
    """
    KPL盘中预警事件检测
    - 严重异动: 持仓/关注股急拉/急跌/大买/大卖
    - 炸板: 持仓涨停票炸板
    - 大幅回撤: 持仓高开低走
    """
    global _kpl_event_seen
    try:
        from kaipanla_client import get_client
        kpl = get_client()
    except Exception:
        return []
    
    alerts = []
    # 构建持仓+关注股代码集合
    my_codes = set()
    for p in (positions or []):
        code = p.get('ts_code', p.get('code', '')).split('.')[0]
        if code:
            my_codes.add(code)
    for w in (watchlist or []):
        code = w.get('ts_code', w.get('code', '')).split('.')[0]
        if code:
            my_codes.add(code)
    
    if not my_codes:
        return alerts
    
    # 1. 严重异动检测(4类型)
    anomaly_types = {90: '🔺急拉', 91: '🔻急跌', 92: '💰大买', 93: '💸大卖'}
    for atype, label in anomaly_types.items():
        try:
            data = kpl.get_severe_anomaly(atype)
            if data and data.get('list'):
                for item in data['list']:
                    if isinstance(item, list) and len(item) >= 2:
                        code = str(item[0])
                        name = str(item[1]) if len(item) > 1 else code
                        if code in my_codes:
                            event_key = f"anomaly_{atype}_{code}_{item[2] if len(item)>2 else ''}"
                            if event_key not in _kpl_event_seen:
                                _kpl_event_seen.add(event_key)
                                pct = item[3] if len(item) > 3 else ''
                                desc = item[4] if len(item) > 4 else ''
                                alerts.append({
                                    'type': 'KPL_ANOMALY',
                                    'level': 'URGENT' if atype in (91, 93) else 'HIGH',
                                    'code': code,
                                    'name': name,
                                    'message': f"{label} {name}({code}) {pct}% {desc}"
                                })
        except Exception:
            pass
    
    # 2. 炸板检测
    try:
        zb = kpl.get_zhaban_realtime()
        if zb and zb.get('list'):
            for item in zb['list']:
                if isinstance(item, list) and len(item) >= 2:
                    code = str(item[0])
                    name = str(item[1]) if len(item) > 1 else code
                    if code in my_codes:
                        event_key = f"zhaban_{code}_{item[2] if len(item)>2 else ''}"
                        if event_key not in _kpl_event_seen:
                            _kpl_event_seen.add(event_key)
                            alerts.append({
                                'type': 'KPL_ZHABAN',
                                'level': 'URGENT',
                                'code': code,
                                'name': name,
                                'message': f"🔴 炸板! {name}({code}) 封单消失"
                            })
    except Exception:
        pass
    
    # 3. 大幅回撤检测
    try:
        retreat = kpl.get_big_retreat()
        if retreat and retreat.get('list'):
            for item in retreat['list']:
                if isinstance(item, list) and len(item) >= 2:
                    code = str(item[0])
                    name = str(item[1]) if len(item) > 1 else code
                    if code in my_codes:
                        event_key = f"retreat_{code}"
                        if event_key not in _kpl_event_seen:
                            _kpl_event_seen.add(event_key)
                            alerts.append({
                                'type': 'KPL_RETREAT',
                                'level': 'HIGH',
                                'code': code,
                                'name': name,
                                'message': f"⚠️ 大幅回撤 {name}({code}) 高开低走"
                            })
    except Exception:
        pass
    
    # 清理过期事件(每1000个清理一次)
    if len(_kpl_event_seen) > 1000:
        _kpl_event_seen = set(list(_kpl_event_seen)[-500:])
    
    return alerts


if __name__ == '__main__':
    sentry_loop()
