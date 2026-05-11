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
import logging

# ─── 路径 ───
BASE_DIR = os.environ.get('YOGA_BASE_PATH', '/Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base')
sys.path.insert(0, BASE_DIR)

import jaeger_core
from kaipanla_client import KaipanlaClient
from yoga_data_contracts import attach_data_freshness, build_daily_freshness, build_empty_freshness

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
COOLDOWN_SECONDS = 1800      # 30 分钟基线冷却（V28-P2.6 起按市场温度动态调整）

# [V28-P2.6] 按市场温度动态冷却映射
COOLDOWN_BY_TEMP = {
    "ice":     600,   # ≤30 冰点：更敏感，10 分钟
    "normal":  1800,  # 30~70 正常：30 分钟
    "hot":     3600,  # >70 亢奋：60 分钟，防滥推
}


def get_dynamic_cooldown():
    """[V28-P2.6] 根据 kpl_market_pulse 温度返回冷却秒数。失败回退到基线 1800s。"""
    try:
        from kpl_market_pulse import market_pulse
        pulse = market_pulse()
        temp = float(pulse.get("temperature_score", 50) or 50)
        if temp <= 30:
            return COOLDOWN_BY_TEMP["ice"], "ice", temp
        if temp >= 70:
            return COOLDOWN_BY_TEMP["hot"], "hot", temp
        return COOLDOWN_BY_TEMP["normal"], "normal", temp
    except Exception:
        return COOLDOWN_SECONDS, "fallback", -1.0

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


def _read_tushare_quote(ts_mod, ts_code):
    try:
        df = ts_mod.realtime_quote(ts_code=ts_code)
    except Exception as e:
        logger.warning(f"Tushare realtime {ts_code} 失败: {e}")
        return {}

    if df is None or not hasattr(df, 'iloc') or len(df) == 0:
        logger.warning(f"Tushare realtime {ts_code} 返回异常类型: {type(df).__name__}")
        return {}

    row = df.iloc[0]
    try:
        price = float(row.get('PRICE', 0))
        if price <= 0:
            return {}
        return {
            'price': price,
            'pre_close': float(row.get('PRE_CLOSE', 0)),
            'open': float(row.get('OPEN', 0)),
            'high': float(row.get('HIGH', 0)),
            'low': float(row.get('LOW', 0)),
            'source': 'Tushare',
        }
    except Exception as e:
        logger.warning(f"Tushare realtime {ts_code} 解析失败: {e}")
        return {}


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
            quote = _read_tushare_quote(ts_mod, ts_code)
            if quote:
                result.update(quote)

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
                quote = _read_tushare_quote(ts_mod, ts_code)
                if quote:
                    result['pre_close'] = quote.get('pre_close', 0)
                    result['open'] = quote.get('open', 0)
                    result['high'] = quote.get('high', 0)
                    result['low'] = quote.get('low', 0)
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
        # [V28-P2.3] 临时关注队列：盘中模式 B 推送的强势股自动入列 30 分钟
        # 形如 {ts_code: {"name":..., "added_at": ts, "expires_at": ts, "source": "...", "ref_price": float}}
        self._temporary_pool = {}
        self._max_total = 25  # 全池上限（持仓+top10+竞价+临时） 防过载

    def add_temporary_focus(
        self,
        ts_code,
        name = "",
        ref_price = 0.0,
        ttl_seconds = 1800,
        source = "mode_b",
    ):
        """[V28-P2.3] 把模式 B 推送的强势股纳入临时关注队列。

        Returns:
            True 表示成功加入或刷新；False 表示已超过总池上限拒绝。
        """
        if not ts_code:
            return False
        now = time.time()
        # 清理已过期
        expired = [k for k, v in self._temporary_pool.items() if v["expires_at"] < now]
        for k in expired:
            self._temporary_pool.pop(k, None)
        # 已存在则刷新过期时间
        if ts_code in self._temporary_pool:
            self._temporary_pool[ts_code]["expires_at"] = now + ttl_seconds
            self._temporary_pool[ts_code]["source"] = source
            return True
        # 池上限检查（持仓+top10+竞价 + 临时）
        already = len(self.targets) + len(self._temporary_pool)
        if already >= self._max_total:
            logger.warning(
                f"[V28] 监控池已达上限 {self._max_total}，拒绝临时关注 {ts_code} ({name})"
            )
            return False
        self._temporary_pool[ts_code] = {
            "name": name or ts_code,
            "added_at": now,
            "expires_at": now + ttl_seconds,
            "source": source,
            "ref_price": ref_price,
        }
        logger.info(
            f"[V28] 临时关注+1: {ts_code} ({name}) ttl={ttl_seconds}s src={source} 池={already+1}/{self._max_total}"
        )
        return True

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

        # [V28-P2.3] 合并临时关注队列（过滤已过期）
        temp_added = 0
        now_ts = time.time()
        for tcode, t in list(self._temporary_pool.items()):
            if t["expires_at"] < now_ts:
                self._temporary_pool.pop(tcode, None)
                continue
            if tcode in new_targets:
                continue
            if len(new_targets) >= self._max_total:
                logger.warning(f"[V28] 池超过 {self._max_total}，跳过临时关注 {tcode}")
                break
            new_targets[tcode] = {
                'name': t.get('name', tcode),
                'cost': t.get('ref_price', 0.0),
                'target': 0,        # 观察模式，不触发止盈
                'stop_loss': 0,     # 观察模式，不触发硬破位
                'is_attack': False,
                'brain_action': 'TEMP',
                'temp_source': t.get('source', 'mode_b'),
                'temp_expires_at': t.get('expires_at'),
            }
            temp_added += 1

        self.targets = new_targets
        self._last_refresh = now
        if new_targets:
            icons = []
            for v in new_targets.values():
                ba = v.get('brain_action', '')
                if v.get('is_attack') and ba == 'BUY':
                    icons.append(f"{v['name']}(⚔️)")
                elif ba == 'TEMP':
                    icons.append(f"{v['name']}(⏱️)")
                elif not ba:  # positions没有brain_action → 持仓防守
                    icons.append(f"{v['name']}(🛡️)")
                else:  # WATCH/REJECT → 观察
                    icons.append(f"{v['name']}(👁️)")
            logger.info(
                f"监控标的刷新({len(new_targets)}只, 临时{temp_added}): {', '.join(icons)}"
            )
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
        accel = self.get_acceleration(ts_code)  # V24
        return {'1min': w1, '3min': w3, '5min': w5, 'acceleration': accel}

    # ── V24: 资金流加速度（二阶导） ──────────────────────────
    def get_acceleration(self, ts_code: str) -> dict:
        """
        计算资金流的一阶导（速度变化率）和二阶导（加速度）。
        通过对比 最近1分钟 vs 前一个1分钟 的资金流速，捕捉:
          - 正加速度: 流入在加速 → 可能启动拉升
          - 负加速度: 流出在加速 → 瀑布杀前兆

        Returns:
            {
                'velocity_now': -1500,    # 最近1min净流量(万)
                'velocity_prev': -600,    # 前1min净流量(万)
                'acceleration': -900,     # 加速度 = 速度差(万/min)
                'accel_ratio': -1.5,      # 加速倍率 = now/prev
                'is_crash_warning': True,  # 瀑布杀早期预警
                'is_surge_warning': False, # 拉升早期预警
            }
        """
        q = self.flow_history.get(ts_code)
        if not q or len(q) < 12:  # 至少需要2分钟数据
            return {}

        # 最近1分钟: 最后6帧
        w_now = self._calc_delta(q, 6)
        # 前一个1分钟: 倒数第12帧到倒数第6帧
        if len(q) >= 12:
            # 手动计算前一个窗口
            idx_start = max(0, len(q) - 12)
            idx_end = max(0, len(q) - 6)
            first = q[idx_start]
            last = q[idx_end]
            dt = last['time'] - first['time']
            if dt < 5:
                return {}
            velocity_prev = (last['net_money'] - first['net_money']) / 10000  # 万
        else:
            return {}

        velocity_now = w_now.get('money_delta', 0) / 10000  # 万
        acceleration = velocity_now - velocity_prev  # 万/min

        # 加速倍率 (避免除零)
        if abs(velocity_prev) > 10:
            accel_ratio = velocity_now / velocity_prev
        else:
            accel_ratio = 0

        # 瀑布杀早期预警
        is_crash_warning = (
            velocity_now < -500 and
            acceleration < -300 and
            accel_ratio > 1.5
        )

        # 拉升早期预警
        is_surge_warning = (
            velocity_now > 500 and
            acceleration > 300 and
            accel_ratio > 1.5
        )

        return {
            'velocity_now': round(velocity_now, 1),
            'velocity_prev': round(velocity_prev, 1),
            'acceleration': round(acceleration, 1),
            'accel_ratio': round(accel_ratio, 2),
            'is_crash_warning': is_crash_warning,
            'is_surge_warning': is_surge_warning,
        }
    # ── END V24 ──────────────────────────────────────────────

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

        # V24: 加速度输出
        accel = mw.get('acceleration', {})
        if accel:
            v_now = accel.get('velocity_now', 0)
            v_prev = accel.get('velocity_prev', 0)
            acc = accel.get('acceleration', 0)
            if abs(acc) > 100:
                direction = '流出加速⚡' if acc < 0 else '流入加速🚀'
                lines.append(
                    f"  📐 加速度: {direction} | "
                    f"当前速度{v_now:+.0f}万/min → 前值{v_prev:+.0f}万/min | "
                    f"加速度{acc:+.0f}万/min²")
            if accel.get('is_crash_warning'):
                lines.append('  🚨 【T0预警】资金流出加速中，瀑布杀风险升高！')
            elif accel.get('is_surge_warning'):
                lines.append('  🚀 【T0预警】资金流入加速中，可能启动拉升！')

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
    """读取当日情绪阶段 [V28: +相变预警增强]"""
    today_str = datetime.datetime.now().strftime('%Y%m%d')
    now_value = datetime.datetime.now()
    result = {}
    freshness = build_empty_freshness(now_value, [f'emotion_phase_{today_str}.json', 'empty_default'])
    selected_date = ''
    try:
        for offset in range(0, 4):
            date_str = (now_value - datetime.timedelta(days=offset)).strftime('%Y%m%d')
            ep_file = os.path.join(TRACK_DIR, f'emotion_phase_{date_str}.json')
            if not os.path.exists(ep_file):
                continue
            with open(ep_file, 'r', encoding='utf-8') as f:
                loaded = json.load(f)
            if not isinstance(loaded, dict) or not loaded:
                continue
            result = loaded
            selected_date = str(loaded.get('date', '') or date_str)
            produced_at = str(loaded.get('generated_at', '') or f'{date_str[:4]}-{date_str[4:6]}-{date_str[6:8]} 00:00:00')
            freshness = build_daily_freshness(
                selected_date,
                produced_at,
                now_value,
                [f'emotion_phase_{today_str}.json', f'emotion_phase_{date_str}.json'],
            )
            if offset > 0:
                logger.warning(f"🌡️ emotion_phase fallback T-{offset}: emotion_phase_{date_str}.json")
            break
    except Exception:
        pass

    # ─── [V28 接线] 相变预警增强 ───
    try:
        from yoga_quant.phase_transition import evaluate as phase_evaluate
        # 读取近5天情绪历史
        history = []
        for i in range(5, 0, -1):
            d = (datetime.datetime.now() - datetime.timedelta(days=i)).strftime('%Y%m%d')
            f_path = os.path.join(TRACK_DIR, f'emotion_phase_{d}.json')
            if os.path.exists(f_path):
                with open(f_path, 'r', encoding='utf-8') as f:
                    day_data = json.load(f)
                history.append({
                    'zt_count': day_data.get('zt_count', day_data.get('limit_up', 0)),
                    'lianban_height': day_data.get('lianban_height', day_data.get('max_lianban', 0)),
                    'zhaban_count': day_data.get('zhaban_count', day_data.get('zhaban', 0)),
                    'money_effect': day_data.get('money_effect', day_data.get('money_effect_score', 50)),
                })
        # 加上今天的数据
        if result:
            history.append({
                'zt_count': result.get('zt_count', result.get('limit_up', 0)),
                'lianban_height': result.get('lianban_height', result.get('max_lianban', 0)),
                'zhaban_count': result.get('zhaban_count', result.get('zhaban', 0)),
                'money_effect': result.get('money_effect', result.get('money_effect_score', 50)),
            })
        if history:
            pt_result = phase_evaluate(history)
            result['v28_phase'] = pt_result.get('phase', '')
            result['v28_phase_confidence'] = pt_result.get('phase_confidence', 0)
            result['v28_transition_warning'] = pt_result.get('transition_warning')
            result['v28_transition_probability'] = pt_result.get('transition_probability', 0)
            # CRITICAL 级推送: 退潮概率 ≥ 70%
            if pt_result.get('transition_warning') and pt_result.get('transition_probability', 0) >= 0.7:
                _warn_key = f"phase_warn_{today_str}"
                if not hasattr(get_emotion_phase, '_warned') or get_emotion_phase._warned != _warn_key:
                    get_emotion_phase._warned = _warn_key
                    try:
                        jaeger_core.push_wechat(
                            f"⚠️【V28 情绪相变预警】{pt_result['phase']}→退潮",
                            f"{pt_result['transition_warning']}\n"
                            f"置信度: {pt_result['phase_confidence']*100:.0f}%\n"
                            f"退潮概率: {pt_result['transition_probability']*100:.0f}%\n"
                            f"原因: {'; '.join(pt_result.get('reason', []))}",
                            module='PhaseTransition'
                        )
                        logger.warning(f"🌡️ [V28] 情绪相变预警已推送: {pt_result['transition_warning']}")
                    except Exception:
                        pass
    except Exception as _pt_err:
        logger.debug(f"[V28] phase_transition 增强跳过: {_pt_err}")

    result = attach_data_freshness(result, {'emotion_phase': freshness})
    if result.get('stale_flags'):
        logger.warning(f"🌡️ emotion_phase stale flags: {','.join(result['stale_flags'])}")
    return result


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

    # [V25.1] 封板率校准 → 情绪感知阈值
    # 退潮期(封板率<P25): 收紧瀑布杀/止损阈值 → 更早预警
    # 主升期(封板率>P75): 适度放宽 → 减少噪音
    _waterfall_threshold = -20_000_000  # 默认: 3分钟流出>2000万
    _stop_margin = 1.01                 # 默认: 止损线上浮1%
    try:
        import json as _json
        _cal_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'track', 'kpl_calibration.json')
        if os.path.exists(_cal_path):
            with open(_cal_path, 'r') as _cf:
                _cal = _json.load(_cf)
            _emo = get_emotion_phase()
            _sr = float(_emo.get('seal_rate', 0) or 0)
            _p25 = _cal.get('seal_rate_p25', 68)
            _p75 = _cal.get('seal_rate_p75', 77)
            if _sr > 0 and _sr <= _p25:
                # 退潮期: 收紧20% (1500万触发, 止损上浮1.5%)
                _waterfall_threshold = -15_000_000
                _stop_margin = 1.015
            elif _sr >= _p75:
                # 主升期: 放宽20% (2500万触发, 止损上浮0.5%)
                _waterfall_threshold = -25_000_000
                _stop_margin = 1.005
    except Exception:
        pass

    # ═══ 🔴 下行触发器 ═══

    # T0: V24 资金流加速度预警 — 瀑布杀尚未形成，但流出正在加速
    # 比 T1 更早触发（T1 需要 3 分钟累积到 2000 万，T0 只需 1 分钟加速度异常）
    if hasattr(detect_anomaly, '_flow_tracker') and detect_anomaly._flow_tracker:
        accel = detect_anomaly._flow_tracker.get_acceleration(ts_code)
        if accel.get('is_crash_warning'):
            v_now = accel.get('velocity_now', 0)
            acc = accel.get('acceleration', 0)
            return (f"🔴 T0预警！资金流出加速中！当前速度{v_now:.0f}万/min，"
                    f"加速度{acc:.0f}万/min²，瀑布杀风险极高")
        elif accel.get('is_surge_warning') and price_swing > 1.5:
            v_now = accel.get('velocity_now', 0)
            return (f"🟢 T0信号！资金流入加速{v_now:.0f}万/min，"
                    f"股价拉升{price_swing:+.1f}%，关注突破")

    # [V32.3] L2 资金背离与对倒识别。ACTIVE_DUMP 是硬风险，不再只做审计日志。
    try:
        from yoga_l2_divergence import evaluate_for_sentry
        if hasattr(detect_anomaly, '_flow_tracker') and detect_anomaly._flow_tracker:
            _report = evaluate_for_sentry(detect_anomaly._flow_tracker, ts_code)
            if _report and _report.is_veto:
                logger.warning(f"⚠️ [V32-L2否决] {ts_code} 命中资金背离-ACTIVE_DUMP! "
                               f"置信{_report.confidence*100:.0f}% (VPIN={_report.vpin:.2f} POI={_report.poi:.2f})")
                return (f"🔴 L2资金背离！ACTIVE_DUMP 置信{_report.confidence*100:.0f}%，"
                        f"VPIN={_report.vpin:.2f} POI={_report.poi:.2f}，主动出货风险")
    except Exception as _l2_err:
        logger.debug(f"[V32] L2背离检测旁路执行失败: {_l2_err}")

    # T1: 瀑布杀 — 3分钟内净流出超阈值且主动砸盘>60% [V25.1: 情绪感知阈值]
    if money < _waterfall_threshold and sell_ratio > 0.6:
        return (f"🔴 瀑布杀！3分钟净流出 {abs(money)/10000:.0f}万，"
                f"主动砸盘占比 {sell_ratio*100:.0f}%，股价短线 {price_swing:+.1f}%")

    # T2: 破止损线 — 股价落入止损价范围内 [V25.1: 情绪感知margin]
    if not target.get('is_attack') and stop_loss > 0 and price > 0:
        if price <= stop_loss * _stop_margin and price_swing < -0.5:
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
    """从 yoga_state.json 和 KPL 获取宏观上下文 [V26: +市场脉搏]"""
    ctx = {'regime_type': 'UNKNOWN', 'regime_score': 50, 'kpl_summary': '', 'pulse_text': ''}
    try:
        if os.path.exists(STATE_FILE):
            with open(STATE_FILE, 'r', encoding='utf-8') as f:
                state = json.load(f)
            regime = state.get('regime', {})
            ctx['regime_type'] = regime.get('type', 'UNKNOWN')
            ctx['regime_score'] = regime.get('score', 50)
    except Exception:
        pass

    # [V26] 市场脉搏 — 替代单一kpl_summary
    try:
        from kpl_market_pulse import market_pulse, format_pulse_for_ai
        pulse = market_pulse()
        ctx['kpl_summary'] = pulse.get('summary', 'KPL数据获取中')
        ctx['pulse_text'] = format_pulse_for_ai(pulse)
        ctx['pulse'] = pulse
    except Exception:
        # 降级：旧逻辑
        try:
            kpl = KaipanlaClient()
            emo = kpl.get_emotion_metrics()
            if emo:
                limit_up = emo.get('limit_up') or emo.get('zt_count')
                limit_down = emo.get('limit_down') or emo.get('dt_count')
                seal_rate = emo.get('seal_rate')
                if all(v is not None for v in (limit_up, limit_down, seal_rate)):
                    ctx['kpl_summary'] = f"涨停{limit_up}家/跌停{limit_down}家/封板率{seal_rate}%"
                elif seal_rate is not None:
                    ctx['kpl_summary'] = f"封板率{seal_rate}%"
                else:
                    ctx['kpl_summary'] = "KPL数据获取中"
        except Exception:
            ctx['kpl_summary'] = "KPL暂不可用"

    return ctx


def summarize_stock_main_monitor(main_monitor: dict) -> str:
    """将主力监控明细压缩为一行观察摘要，供日志和 AI prompt 使用。"""
    rows = main_monitor.get('List', []) if isinstance(main_monitor, dict) else []
    if not isinstance(rows, list) or not rows:
        return '（主力监控暂无有效数据）'

    prices = []
    amounts = []
    for row in rows[:20]:
        if not isinstance(row, list) or len(row) < 5:
            continue
        try:
            amounts.append(float(row[3]))
        except (TypeError, ValueError):
            pass
        try:
            prices.append(float(row[4]))
        except (TypeError, ValueError):
            pass

    if not amounts and not prices:
        return '（主力监控结构存在，但可解析字段不足）'

    total_amount = sum(amounts) / 10000 if amounts else 0
    min_price = min(prices) if prices else 0
    max_price = max(prices) if prices else 0
    return (
        f"主力监控近{min(len(rows), 20)}笔 | 金额{total_amount:.0f}万 | "
        f"价格区间{min_price:.2f}-{max_price:.2f}"
    )


def run_ai_reasoning(ts_code: str, target: dict, trigger: str,
                     realtime: dict, macro: dict, flow_tracker=None, main_monitor_text: str = ''):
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

    # ─── V25: AI 校准画像注入 ───
    # [V28-P2.1] 可见性：记录画像是否真注入，并在样本不足时输出 warning，而不是静默
    calibration_text = ""
    try:
        from jaeger_judgement_backtest import load_ai_profile, format_ai_calibration
        profile = load_ai_profile()
        calibration_text = format_ai_calibration(profile)
        if calibration_text:
            logger.info(
                f"📊 [V28] AI 校准画像已注入 prompt | 样本={profile.get('sample_size',0)} "
                f"胜率={profile.get('overall_win_rate',0)*100:.0f}% "
                f"偏差={len(profile.get('known_biases', []))}条"
            )
        else:
            if not profile:
                _why = "profile=空文件/缺失"
            else:
                _why = f"样本{profile.get('sample_size', 0)}<5"
            logger.warning(f"⚠️ [V28] AI 校准画像未注入 ({_why})")
    except Exception as e:
        logger.error(f"[V28] AI 校准画像加载失败: {e}")

    # ─── V25.1: 封板率校准位置注入 ───
    seal_position_text = ""
    try:
        import json as _json
        _cal_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'track', 'kpl_calibration.json')
        if os.path.exists(_cal_path):
            with open(_cal_path, 'r') as _cf:
                _cal = _json.load(_cf)
            seal_rate = float(macro.get('kpl_summary', '').split('封板率')[-1].replace('%', '').strip() or 0) if '封板率' in macro.get('kpl_summary', '') else 0
            if seal_rate > 0:
                p75 = _cal.get('seal_rate_p75', 77)
                p25 = _cal.get('seal_rate_p25', 68)
                if seal_rate >= p75:
                    seal_position_text = f"\n【封板率校准】当前{seal_rate:.1f}%处于P75({p75}%)以上=主升期,你的判断可以更果断"
                elif seal_rate <= p25:
                    seal_position_text = f"\n【封板率校准】当前{seal_rate:.1f}%处于P25({p25}%)以下=偏弱期,应更保守,不追涨"
                else:
                    seal_position_text = f"\n【封板率校准】当前{seal_rate:.1f}%处于P25-P75中性区间"
    except Exception:
        pass

    # ─── V26: 个股X光透视注入 ───
    xray_text = ""
    try:
        from kpl_stock_xray import xray_stock, format_xray_for_ai
        xr = xray_stock(ts_code.split('.')[0])
        xray_text = "\n" + format_xray_for_ai(xr)
    except Exception:
        pass

    # ─── V26: 市场脉搏注入 ───
    pulse_text = macro.get('pulse_text', '')

    # ─── [V28-P2.2] AI 过度悲观/亢奋 bias 校正 (verdict_diversity_check) ───
    diversity_text = ""
    try:
        import datetime as _dt
        from yoga_verdict_diversity import diversity_correction_text
        _today_str = _dt.datetime.now().strftime("%Y%m%d")
        diversity_text, _div_summary = diversity_correction_text(_today_str)
        if diversity_text:
            logger.warning(
                f"🌡️ [V28] 注入反向降温提示: dominant={_div_summary['dominant']} "
                f"ratio={_div_summary['dominant_ratio']*100:.0f}% n={_div_summary['total']}"
            )
            diversity_text = "\n" + diversity_text
    except Exception as _e:
        logger.debug(f"[V28] diversity_correction 跳过: {_e}")

    # ─── [V28 接线] 相变预警文本 ───
    phase_warning_text = ""
    v28_phase = emo_phase.get('v28_phase', '')
    v28_tw = emo_phase.get('v28_transition_warning')
    if v28_phase:
        phase_warning_text = f"\n【V28情绪相变】：{v28_phase} (置信度{emo_phase.get('v28_phase_confidence', 0)*100:.0f}%)"
        if v28_tw:
            phase_warning_text += f"\n{v28_tw}"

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
【情绪阶段】：{emo_desc} — {emo_note}{seal_position_text}{phase_warning_text}
{calibration_text}{xray_text}{diversity_text}

{pulse_text}

【刚刚爆发的盘面异动】：
{trigger}

【L2微观资金流速（多时间窗口切片）】：
{flow_report}

【主力监控补充】：
{main_monitor_text or '（主力监控未注入）'}

你的任务：用不超过90个字，给我下达操盘判断。
必须包含：①定性（洗盘/出货/抢筹/假突破？看穿资金流的真实意图）②战术指令（清仓/减仓/加仓/持有观望/挂单止盈？）③一句话逻辑。
禁止写风险提示和免责声明，直接下达战术指令！"""

    logger.info(f"🧠 {ts_code} 召唤 AI 交易员推演...")

    # [V26] 三层AI递进调用: 豆包速报→Qwen详判→fallback
    ai_judgment = None
    try:
        from yoga_ai_router import YogaAIRouter
        router = YogaAIRouter()
        # 第一层：豆包速报(0.5s) — 快速初判
        ai_judgment = router.call("speed", prompt, timeout=8)
    except Exception as e:
        logger.warning(f"AI路由器速报失败: {e}")

    if not ai_judgment:
        try:
            from yoga_ai_integration import call_yoga_ai
            ai_judgment = call_yoga_ai(prompt, timeout=15, module='AI_Sentry')
        except Exception as e:
            logger.warning(f"统一AI桥失败: {e}")

    if not ai_judgment:
        ai_judgment = "⚠️ AI 连接中断，请立刻人工判断！"

    # ── V25: 数学否决层 —— 纯规则校验 AI 判断 ──
    math_veto_result = None
    try:
        from yoga_math_veto import math_veto
        math_veto_result = math_veto(ts_code, ai_judgment, trigger)
        if math_veto_result.vetoed or math_veto_result.warnings:
            ai_judgment = math_veto_result.annotated_verdict
            if math_veto_result.vetoed:
                logger.info(f"🚫 {ts_code} 数学否决: {math_veto_result.veto_reasons}")
            elif math_veto_result.downgraded_to:
                logger.info(f"⚖️ {ts_code} 数学降级→{math_veto_result.downgraded_to}: {math_veto_result.veto_reasons}")
    except Exception as _mv_err:
        logger.warning(f"数学否决层异常(不影响主流程): {_mv_err}")
    # ── END V25 数学否决 ──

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
            source="Sentry",
            ts_code=ts_code,
            name=target.get('name', ts_code),
            price=price,
            pct_chg=pct,
            alert_type=trigger.split('！')[0].split('!')[0].replace('🔴 ', '').replace('🟢 ', '').strip()[:20],
            alert_detail=trigger[:200],
            ai_verdict=ai_judgment,
            context={
                "cost": target.get('cost', 0),
                "stop_loss": target.get('stop_loss', 0),
                "target": target.get('target', 0),
                "regime_type": macro.get('regime_type', ''),
                "regime_score": macro.get('regime_score', 0),
            }
        )
    except Exception as _jl_err:
        logger.warning(f"判断记录失败(不影响主流程): {_jl_err}")
    # ── END V24 Phase 1 ──

    # ── [V28-P2.4] 推送前数学硬否决拦截 ──
    # 当数学层 vetoed=True 且 trigger 是绿色（看多）异动时，
    # 不再推送 AI 的看多建议（避免追高埋人）；改用 INFO 等级仅写日志/缓冲。
    veto_intercept = False
    if math_veto_result is not None and getattr(math_veto_result, "vetoed", False):
        if not is_bearish:  # 绿色/上行触发 + 数学硬否决 → 拦截推送
            veto_intercept = True
            logger.warning(
                f"🚫 [V28] {ts_code} 推送被拦截：trigger={trigger_head[:30]} | "
                f"reasons={getattr(math_veto_result, 'veto_reasons', [])}"
            )

    # ── [V29-④c] XGBoost 三票门禁：仅对绿色/看多 trigger 生效 ──
    # XGBoost 模型未训练时自动 cold_start 通过；模型训练后将拦截 P(t2≥3%)<0.6 的低胜率 BUY。
    xgb_intercept = False
    xgb_gate_summary = ""
    if not veto_intercept and not is_bearish:
        try:
            from yoga_xgb_gate import evaluate_buy_gate
            from yoga_features import build_features
            _gate_features = build_features({
                "rsi14": locals().get("rsi", None),
                "volume_ratio": locals().get("volume_ratio", None),
                "consecutive_limits": locals().get("consecutive_limits", 0),
                "ai_verdict": ai_reply if isinstance(ai_reply, str) else str(ai_reply or ""),
            })
            _gate = evaluate_buy_gate(
                _gate_features,
                ai_verdict=ai_reply if isinstance(ai_reply, str) else str(ai_reply or ""),
                math_veto_result=math_veto_result,
            )
            xgb_gate_summary = _gate.get("reason", "")
            if not _gate.get("passed", True) and _gate.get("P(t2>=3%)") is not None:
                # 仅当模型已训练且打分低于阈值才拦截；cold_start 不阻断
                xgb_intercept = True
                logger.warning(
                    f"🚫 [V29-④c] {ts_code} BUY 门禁拦截 | {xgb_gate_summary}"
                )
            else:
                logger.info(
                    f"🎯 [V29-④c] {ts_code} BUY 门禁: {xgb_gate_summary}"
                )
        except Exception as _gate_err:
            logger.debug(f"[V29-④c] gate 评估跳过: {_gate_err}")

    # ── 快路径: 立即推送 AI 判断 (~1.7s) ──
    # V25: 推送预算控制
    if veto_intercept:
        # 数学硬否决场景：仅日志，不推送（保留判决记录用于回测）
        logger.info(f"📵 {ts_code} 数学硬否决推送拦截 → 仅日志，不发企微")
    elif xgb_intercept:
        # [V29-④c] XGBoost 三票门禁拦截：模型已训练且打分 < 阈值
        logger.info(f"📵 [V29-④c] {ts_code} XGBoost 门禁拦截 → 仅日志，不发企微 | {xgb_gate_summary}")
    else:
        try:
            from yoga_push_budget import push_budget, classify_push_level
            push_level = classify_push_level(trigger)
            pushed = push_budget.push(push_level, title, body, module='AI_Sentry')
            if pushed:
                logger.info(f"✅ {ts_code} AI判断已推送 [{push_level}]")
            else:
                logger.info(f"📊 {ts_code} AI判断被预算拦截→INFO缓冲 [{push_level}]")
        except ImportError:
            # 降级：push_budget 模块不可用时直接推送
            try:
                jaeger_core.push_wechat(title, body, module='AI_Sentry')
                logger.info(f"✅ {ts_code} AI判断已推送(无预算控制)")
            except Exception as e:
                logger.error(f"推送失败: {e}")
        except Exception as e:
            logger.error(f"推送失败: {e}")

    # ── V24 Phase 4: Vision 异步确认（后台线程，不阻塞） ──
    def _async_vision_confirm():
        try:
            from yoga_vision_analyst import vision_confirm
            from yoga_wyckoff_anchor import load_anchors
            anchors = load_anchors().get(ts_code, {})
            code6 = ts_code.split('.')[0]
            vision_result = vision_confirm(
                code6, trigger, flow_report,
                anchors=anchors,
                exec_instructions=anchors.get('exec_instructions', '')
            )
            if vision_result and vision_result.get('vision_text'):
                vt = vision_result['vision_text']
                conf = vision_result.get('confidence', 0)
                confirmed = '✅确认' if vision_result.get('confirm') else '❌否决'
                vision_title = f"🔭【Vision {confirmed}】{target['name']} 置信{conf*100:.0f}%"
                vision_body = f"""**🔭 Vision 对抗性确认 — {target['name']}({ts_code})**

{confirmed} · 置信度 {conf*100:.0f}%

📊 **触发事件**: {trigger[:80]}
🧠 **AI判断**: 「{ai_judgment[:60]}」

🔭 **Vision 分析**:
「{vt[:300]}」"""
                jaeger_core.push_wechat(vision_title, vision_body, module='Vision')
                logger.info(f"🔭 {ts_code} Vision 异步推送: {confirmed} ({conf*100:.0f}%)")
        except Exception as _vis_err:
            logger.warning(f"Vision 异步确认失败(不影响主流程): {_vis_err}")

    import threading
    threading.Thread(target=_async_vision_confirm, daemon=True).start()
    # ── END V24 Phase 4 ──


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
    logger.info("  YOGA AI Sentry Trader V3.2 启动 [V26: +X光+脉搏+共振雷达]")
    logger.info("═" * 60)

    kpl = KaipanlaClient()
    pos_mgr = PositionManager()
    tracker = MicroFlowTracker()
    detect_anomaly._flow_tracker = tracker  # V24: 绑定加速度数据源
    seal_tracker = {}    # 涨停封单跟踪缓存

    # [V27.1] 双模式分频扫描
    _last_mode_a_scan = 0
    _MODE_A_INTERVAL = 900   # 15分钟: 模式A全量扫描
    _last_mode_b_scan = 0
    _MODE_B_INTERVAL = 120   # 2分钟: 模式B实时狙击
    _dual_scanner = None     # 持久化Scanner实例(保持pending_seals状态)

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

            # ═══ [V26] KPL事件流检测(激活孤儿函数) ═══
            try:
                positions = [{'ts_code': k, **v} for k, v in targets.items()]
                kpl_alerts = check_kpl_events(positions, [])
                for alert in kpl_alerts:
                    ts_match = None
                    for ts_code, info in targets.items():
                        if ts_code.startswith(alert['code']):
                            ts_match = (ts_code, info)
                            break
                    if ts_match and alert.get('level') in ('URGENT', 'HIGH'):
                        ts_code, info = ts_match
                        last_t = ALERT_COOLDOWN.get(ts_code, 0)
                        # [V28-P2.6] 按市场温度动态决定冷却窗口
                        cd_secs, cd_band, cd_temp = get_dynamic_cooldown()
                        if time.time() - last_t >= cd_secs:
                            realtime = fetch_realtime_price(ts_code, kpl_client=kpl)
                            if realtime:
                                run_ai_reasoning(ts_code, info, alert['message'],
                                               realtime, macro, flow_tracker=tracker)
                                ALERT_COOLDOWN[ts_code] = time.time()
            except Exception as _kpl_err:
                logger.warning(f"KPL事件流检测异常: {_kpl_err}")

            # ═══ [V27.1] 模式A: 15min全量扫描 + 市场脉搏 ═══
            if time.time() - _last_mode_a_scan >= _MODE_A_INTERVAL:
                try:
                    from kpl_market_pulse import get_temperature, find_hot_sectors
                    from kpl_convergence_radar import DualModeScanner

                    temp = get_temperature()
                    logger.info(f"🌡️ 市场温度: {temp}")

                    # 初始化持久Scanner(保持pending状态跨周期)
                    if _dual_scanner is None:
                        _dual_scanner = DualModeScanner()

                    if temp >= 50:
                        hot = find_hot_sectors()
                        if hot:
                            results = _dual_scanner.scan_dual_mode(hot)

                            # 板块概况(含龙头状态)
                            sector_parts = []
                            for h in hot[:3]:
                                sus = h['sustainability']
                                dragon = sus.get('dragon_name', '')
                                if dragon:
                                    sector_parts.append(f"{h['name']}(龙头{dragon} {sus['detail'][:15]})")
                                else:
                                    sector_parts.append(f"{h['name']}({sus['level']})")
                            sector_info = "\n".join(sector_parts)

                            # ── 模式A推送(≥65分) ──
                            for r in results["mode_a"][:3]:
                                dims = r.get("dims", {})
                                dim_str = " ".join(f"{k}{v['score']}" for k, v in dims.items())
                                dragon_str = "🐉龙一" if r.get("dragon") else ""
                                title = f"🎯【回调猎手】{r['name']}({r['code']}) {dragon_str}"
                                body = (
                                    f"板块: {sector_info}\n"
                                    f"得分: {r['total']}/100 | {dim_str}\n"
                                    f"📍 {dims.get('入场时机', {}).get('detail', '?')}\n"
                                    f"当前: +{r['pct']:.1f}% | 扫描{r['scan_time']}"
                                )
                                jaeger_core.push_wechat(title, body, module='DualMode')
                                try:
                                    from kpl_intraday_tracker import record_discovery
                                    record_discovery(r['code'], r['name'], r['total'],
                                                   r.get('dims', {}), 0, r.get('scan_time'),
                                                   mode='A', dragon=r.get('dragon', False))
                                except: pass

                            # ── 模式A附带的B结果(仅🔴高推送) ──
                            for r in results["mode_b"]:
                                if r.get("discrimination") != "🔴高":
                                    continue
                                dims = r.get("dims", {})
                                dim_str = " ".join(f"{k}{v['score']}" for k, v in dims.items())
                                title = f"🚀【动量狙击】{r['name']}({r['code']}) 区分度{r['discrimination']}"
                                body = (
                                    f"板块: {sector_info}\n"
                                    f"得分: {r['total']}/100 | {dim_str}\n"
                                    f"📍 {dims.get('封单预判', {}).get('detail', '?')}\n"
                                    f"📐 {dims.get('分时加速', {}).get('detail', '?')}\n"
                                    f"当前: +{r['pct']:.1f}% | ⚠️博弈性质"
                                )
                                jaeger_core.push_wechat(title, body, module='DualMode')
                                try:
                                    from kpl_intraday_tracker import record_discovery
                                    record_discovery(r['code'], r['name'], r['total'],
                                                   r.get('dims', {}), 0, r.get('scan_time'),
                                                   mode='B', discrimination=r.get('discrimination'))
                                except: pass

                            # ── 所有模式B结果记录(含🟡🟠,用于验证区分度) ──
                            for r in results["mode_b"]:
                                if r.get("discrimination") == "🔴高":
                                    continue
                                try:
                                    from kpl_intraday_tracker import record_discovery
                                    record_discovery(r['code'], r['name'], r['total'],
                                                   r.get('dims', {}), 0, r.get('scan_time'),
                                                   mode='B', discrimination=r.get('discrimination'))
                                except: pass

                            a_count = len(results["mode_a"])
                            b_high = sum(1 for r in results["mode_b"] if r.get("discrimination") == "🔴高")
                            logger.info(f"🎯 模式A扫描: 温度{temp} A命中{a_count} B🔴{b_high}")
                        else:
                            logger.info(f"🌡️ 温度{temp}≥50但无强持续板块")
                    else:
                        logger.info(f"⛔ 温度{temp}<50 盘中选股暂停")

                    _last_mode_a_scan = time.time()
                except Exception as _dual_err:
                    logger.warning(f"模式A扫描异常: {_dual_err}")
                    _last_mode_a_scan = time.time()

            # ═══ [V27.1] 模式B: 2min实时狙击(轻量级联) ═══
            if _dual_scanner and time.time() - _last_mode_b_scan >= _MODE_B_INTERVAL:
                try:
                    rt_signals = _dual_scanner.realtime_mode_b()
                    for sig in rt_signals:
                        dragon = sig.get("dragon", {})
                        dragon_line = ""
                        if dragon.get("sealed"):
                            status = "炸板中⚠️" if dragon.get("zhaban") else f"封稳({dragon.get('boards',1)}板)✅"
                            dragon_line = f"龙头: {dragon.get('name','')} {status}"
                        else:
                            dragon_line = "龙头: 无封板"

                        risk_line = f" | ⚠️{sig['risk']}" if sig.get("risk") else ""
                        radar_tag = " [雷达新发现]" if sig.get("from_radar") else ""

                        title = f"{sig['level']}【实时狙击】{sig['name']}({sig['code']}){radar_tag}"
                        body = (
                            f"板块: {sig['sector']}\n"
                            f"{dragon_line}{risk_line}\n"
                            f"涨幅: +{sig['pct']:.1f}%\n"
                            f"⏰ {sig['first_seen']}触发 → {sig['confirm_time']}确认(3min)"
                        )
                        jaeger_core.push_wechat(title, body, module='DualMode-RT')

                        # 记录
                        try:
                            from kpl_intraday_tracker import record_discovery
                            record_discovery(sig['code'], sig['name'], 0,
                                           {"dragon": dragon, "sector": sig["sector"]},
                                           0, sig['confirm_time'],
                                           mode='B-RT', discrimination=sig['level'])
                        except: pass

                    _last_mode_b_scan = time.time()
                except Exception as _rt_err:
                    logger.debug(f"实时B扫描异常: {_rt_err}")
                    _last_mode_b_scan = time.time()

            for ts_code, info in targets.items():
                try:
                    # 1. 获取实时股价（KPL L2 优先 → Tushare 兜底）
                    realtime = fetch_realtime_price(ts_code, kpl_client=kpl)
                    if not realtime or realtime.get('price', 0) <= 0:
                        continue

                    # V17.4: cost=0时自动填充
                    if info['cost'] == 0 and realtime.get('open', 0) > 0:
                        info['cost'] = realtime['open']
                        if info.get('target', 0) == 0:
                            info['target'] = realtime['open'] * 1.06
                        if info.get('stop_loss', 0) == 0:
                            info['stop_loss'] = realtime['open'] * 0.97

                    # ─── [V28 接线] ATR 动态止损重算 ───
                    # 仅对防守持仓(非攻击仓)重算止损，且止损只上移不下移
                    if not info.get('is_attack') and info['cost'] > 0 and info['stop_loss'] > 0:
                        try:
                            from yoga_quant_models import atr_dynamic_stop
                            _cur_price = realtime['price']
                            # 简易持仓天数估算（从 yoga_state 读）
                            _hold_days = info.get('holding_days', 1)
                            # 快速获取日线数据(使用 relay 缓存)
                            _daily_path = os.path.join(TRACK_DIR, 'daily_cache',
                                                       f"{ts_code.replace('.', '_')}_daily.json")
                            if os.path.exists(_daily_path):
                                with open(_daily_path, 'r') as _df:
                                    _dd = json.load(_df)
                                _closes = [float(r.get('close', 0)) for r in _dd[-20:]] if isinstance(_dd, list) else []
                                _highs = [float(r.get('high', 0)) for r in _dd[-20:]] if isinstance(_dd, list) else []
                                _lows = [float(r.get('low', 0)) for r in _dd[-20:]] if isinstance(_dd, list) else []
                                if len(_closes) >= 5:
                                    _atr_result = atr_dynamic_stop(
                                        entry_price=info['cost'],
                                        current_price=_cur_price,
                                        closes=_closes,
                                        highs=_highs,
                                        lows=_lows,
                                        holding_days=_hold_days,
                                        market_volatility=macro.get('regime_score', 50),
                                        is_trend_stock=info.get('brain_action') == 'BUY',
                                    )
                                    _new_stop = _atr_result.get('stop_loss_price', 0)
                                    # 单调性约束：止损只上移
                                    if _new_stop > info['stop_loss']:
                                        logger.info(
                                            f"📐 [V28] {ts_code} 动态止损上移: "
                                            f"{info['stop_loss']:.2f} → {_new_stop:.2f} "
                                            f"({_atr_result.get('method', '')})"
                                        )
                                        info['stop_loss'] = _new_stop
                        except Exception as _atr_err:
                            logger.debug(f"[V28] ATR 止损跳过 {ts_code}: {_atr_err}")

                    # 2. 获取 KPL 红球微观资金
                    query_code = ts_code.split('.')[0]
                    redball = kpl.get_red_ball(query_code)
                    main_monitor_text = ''
                    try:
                        main_monitor = kpl.get_stock_main_monitor(query_code)
                        if main_monitor:
                            main_monitor_text = summarize_stock_main_monitor(main_monitor)
                    except Exception as _mm_err:
                        logger.debug(f"主力监控摘要跳过 {ts_code}: {_mm_err}")

                    # 3. 更新滑窗
                    tracker.update(ts_code, redball, realtime)

                    # 4. 计算 3 分钟的变化量
                    delta = tracker.get_window_delta(ts_code)

                    # ═══ 三层异动检测（优先级：KPL雷达 > 涨停池 > 数值触发） ═══
                    trigger = None

                    # 5a. KPL 盘中雷达精确匹配
                    radar_hit = check_kpl_radar(info['name'], kpl)
                    if radar_hit:
                        trigger = radar_hit

                    # 5b. 涨停池封单炸板检测
                    if not trigger:
                        pool_hit = check_limit_up_pool(query_code, info['name'], kpl, seal_tracker)
                        if pool_hit:
                            trigger = pool_hit

                    # 5c. 数值型异动检测
                    if not trigger:
                        trigger = detect_anomaly(ts_code, info, delta, realtime)

                    if trigger:
                        last_t = ALERT_COOLDOWN.get(ts_code, 0)
                        # [V28-P2.6] 按市场温度动态调整冷却窗口
                        cd_secs, cd_band, cd_temp = get_dynamic_cooldown()
                        if time.time() - last_t < cd_secs:
                            remaining = int(cd_secs - (time.time() - last_t))
                            logger.info(
                                f"⏳ {ts_code} 命中异动但处于冷却期（剩余 {remaining}秒, "
                                f"温度档={cd_band} t={cd_temp:.0f} 窗口={cd_secs}s）"
                            )
                            continue

                        run_ai_reasoning(ts_code, info, trigger, realtime, macro,
                                         flow_tracker=tracker,
                                         main_monitor_text=main_monitor_text)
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
    
    # [V32] 信号语义去重
    try:
        from yoga_signal_deduplicator import should_forward
        filtered_alerts = []
        for a in alerts:
            sig = {
                "headline": a["message"],
                "symbol": a["name"],
                "category": a["type"],
            }
            if should_forward(sig) is not None:
                filtered_alerts.append(a)
            else:
                logger.info(f"🧹 [V32] KPL 预警信号被语义去重拦截: {a['message'][:20]}")
        alerts = filtered_alerts
    except ImportError:
        pass

    return alerts


if __name__ == '__main__':
    sentry_loop()
