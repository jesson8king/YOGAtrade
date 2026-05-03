"""
watchlist_sentry.py — Watchlist 蓄能哨兵
=========================================
核心理念：不做瞬时判定，而是持续观测、累积能量、达标触发。

五大能量槽：
  1. 资金蓄能 (fund_energy)    — 持续净流入累积，量变引发质变
  2. 量能蓄能 (vol_energy)     — 量比持续放大，筹码在换手
  3. 动能蓄能 (momentum_energy)— 价格沿一个方向持续推进
  4. 压力测试 (pressure_test)  — 反复触碰关键价位，突破在即
  5. 综合共振 (resonance)      — 多槽同时高位，共振触发

每轮心跳调用 sentry.tick()，内部完成：
  拉数据 → 更新快照 → 给各能量槽充能/衰减 → 检查是否达标 → 推送

用法（嵌入 jaeger_sentinel.py）：
    from watchlist_sentry import WatchlistSentry

    sentry = WatchlistSentry(
        relay_url='http://127.0.0.1:5088',
        push_func=your_push_function,   # push_func(title, body)
        base_path='/Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base',
    )

    # 盘中心跳循环内：
    sentry.tick()

    # 盘后清理：
    sentry.reset_daily()
"""

import json
import os
import time
import math
import requests
from datetime import datetime
from dataclasses import dataclass, field
from threading import Lock
from typing import Callable

# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
#  常量与默认值
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

CONFIG_SEARCH_PATHS = [
    'track/watchlist_triggers.json',
    'watchlist_triggers.json',
    'output/watchlist_triggers.json',
]

# 能量条满值
MAX_ENERGY = 100.0

# 默认全局参数
DEFAULT_GLOBAL = {
    'cooldown_min':       30,      # 同股推送冷却（分钟）
    'tick_interval_hint': 120,     # 预期心跳间隔（秒），用于归一化
    'decay_rate':         0.05,    # 每轮自然衰减比例（5%）
    'resonance_threshold': 0.6,   # 共振触发：至少N个槽超过60%
    'resonance_min_slots': 2,     # 共振触发：至少几个槽
}


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
#  数据结构
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

@dataclass
class Snapshot:
    """单只股票的实时快照"""
    code: str
    name: str           = ''
    price: float        = 0.0
    prev_close: float   = 0.0
    change_pct: float   = 0.0     # 涨跌幅 %
    volume: int         = 0       # 当日累计成交量（手）
    amount: float       = 0.0     # 当日累计成交额（元）
    vol_ratio: float    = 0.0     # 量比
    net_inflow: float   = 0.0     # 当日累计净流入（元）
    day_high: float     = 0.0
    day_low: float      = 0.0
    bid1: float         = 0.0     # 买一价
    ask1: float         = 0.0     # 卖一价
    timestamp: float    = 0.0


@dataclass
class EnergyState:
    """单只股票的能量状态"""
    # 五大能量槽 [0, MAX_ENERGY]
    fund_energy: float      = 0.0   # 资金蓄能
    vol_energy: float       = 0.0   # 量能蓄能
    momentum_energy: float  = 0.0   # 动能蓄能
    pressure_hits: int      = 0     # 压力位触碰次数
    pressure_energy: float  = 0.0   # 压力测试能量

    # 历史快照用于计算增量
    prev_net_inflow: float  = 0.0
    prev_volume: int        = 0
    prev_price: float       = 0.0
    price_trend: list       = field(default_factory=list)  # 最近N轮涨跌方向

    # 推送冷却
    last_push_ts: float     = 0.0
    push_count_today: int   = 0

    # 已触发的槽（避免同一轮重复报）
    fired_slots: set        = field(default_factory=set)


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
#  能量计算引擎
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

class EnergyEngine:
    """无状态的纯计算引擎，负责充能/衰减/判定"""

    @staticmethod
    def charge_fund(state: EnergyState, snap: Snapshot, cfg: dict) -> tuple[float, str]:
        """
        资金蓄能：追踪增量净流入
        每轮净流入增量为正 → 充能，为负 → 加速衰减
        连续多轮流入，能量逐步攀升

        配置项:
          fund_charge_scale: 每1000万净流入充多少能量（默认8）
          fund_threshold:    触发阈值（默认75）
        """
        scale = cfg.get('fund_charge_scale', 8.0)
        threshold = cfg.get('fund_threshold', 75.0)

        # 增量净流入（本轮 - 上轮）
        delta_inflow = snap.net_inflow - state.prev_net_inflow
        state.prev_net_inflow = snap.net_inflow

        # 充能：每1000万净流入 → +scale 点能量
        if delta_inflow > 0:
            charge = (delta_inflow / 1e7) * scale
            state.fund_energy = min(MAX_ENERGY, state.fund_energy + charge)
        else:
            # 净流出时加速衰减（衰减量是流出的一半效果）
            drain = abs(delta_inflow / 1e7) * scale * 0.5
            state.fund_energy = max(0, state.fund_energy - drain)

        # 判定
        if state.fund_energy >= threshold and 'fund' not in state.fired_slots:
            state.fired_slots.add('fund')
            # 格式化净流入金额
            inflow_wan = snap.net_inflow / 1e4
            return (state.fund_energy,
                    f"💰 资金蓄能 {state.fund_energy:.0f}%"
                    f"（累计净流入 {inflow_wan:+.0f}万，量变将至）")

        return (state.fund_energy, '')

    @staticmethod
    def charge_volume(state: EnergyState, snap: Snapshot, cfg: dict) -> tuple[float, str]:
        """
        量能蓄能：量比持续高位 → 充能，回落 → 衰减
        不看单次量比暴涨，看的是"量比持续维持在高位"

        配置项:
          vol_base:       量比基准线（低于此值衰减，默认1.5）
          vol_charge_k:   超出基准线部分的充能系数（默认12）
          vol_threshold:  触发阈值（默认70）
        """
        base = cfg.get('vol_base', 1.5)
        k = cfg.get('vol_charge_k', 12.0)
        threshold = cfg.get('vol_threshold', 70.0)

        if snap.vol_ratio > base:
            # 超出部分充能，量比越高充越快
            excess = snap.vol_ratio - base
            charge = excess * k
            state.vol_energy = min(MAX_ENERGY, state.vol_energy + charge)
        else:
            # 量比低于基准线，缓慢衰减
            state.vol_energy = max(0, state.vol_energy * 0.90)

        if state.vol_energy >= threshold and 'vol' not in state.fired_slots:
            state.fired_slots.add('vol')
            return (state.vol_energy,
                    f"📊 量能蓄能 {state.vol_energy:.0f}%"
                    f"（量比 {snap.vol_ratio:.1f} 持续放大，筹码加速换手）")

        return (state.vol_energy, '')

    @staticmethod
    def charge_momentum(state: EnergyState, snap: Snapshot, cfg: dict) -> tuple[float, str]:
        """
        动能蓄能：价格连续同向推进 → 充能，反向 → 快速泄能
        核心：连续性比幅度更重要

        配置项:
          momentum_lookback:   记录最近几轮方向（默认10）
          momentum_threshold:  触发阈值（默认70）
          momentum_direction:  只关注哪个方向 'up'/'down'/'both'（默认'up'）
        """
        lookback = cfg.get('momentum_lookback', 10)
        threshold = cfg.get('momentum_threshold', 70.0)
        direction_filter = cfg.get('momentum_direction', 'up')

        # 计算本轮价格变化
        if state.prev_price > 0:
            delta = snap.price - state.prev_price
            delta_pct = delta / state.prev_price * 100
        else:
            delta = 0
            delta_pct = 0

        state.prev_price = snap.price

        # 记录方向：+1 涨, -1 跌, 0 平
        if delta_pct > 0.05:
            state.price_trend.append(1)
        elif delta_pct < -0.05:
            state.price_trend.append(-1)
        else:
            state.price_trend.append(0)

        # 只保留最近 lookback 轮
        if len(state.price_trend) > lookback:
            state.price_trend = state.price_trend[-lookback:]

        # 计算连续性得分
        if len(state.price_trend) >= 3:
            recent = state.price_trend[-lookback:]
            up_count = sum(1 for x in recent if x > 0)
            down_count = sum(1 for x in recent if x < 0)
            total = len(recent)

            # 看哪个方向占优
            if direction_filter == 'up':
                consistency = up_count / total
            elif direction_filter == 'down':
                consistency = down_count / total
            else:  # both — 取占优的一方
                consistency = max(up_count, down_count) / total

            # 连续性 × 幅度 → 充能
            abs_move = abs(snap.change_pct)
            charge = consistency * abs_move * 5  # 一致性80% + 涨1% → +4能量
            state.momentum_energy = min(MAX_ENERGY,
                                        state.momentum_energy + charge)

            # 如果方向翻转严重，快速泄能
            if direction_filter == 'up' and down_count > up_count:
                state.momentum_energy *= 0.7
            elif direction_filter == 'down' and up_count > down_count:
                state.momentum_energy *= 0.7
        else:
            # 数据不足，小幅衰减
            state.momentum_energy *= 0.95

        if state.momentum_energy >= threshold and 'momentum' not in state.fired_slots:
            state.fired_slots.add('momentum')
            trend_desc = "持续走强" if snap.change_pct > 0 else "持续走弱"
            return (state.momentum_energy,
                    f"🚀 动能蓄能 {state.momentum_energy:.0f}%"
                    f"（{trend_desc}，涨跌幅 {snap.change_pct:+.1f}%）")

        return (state.momentum_energy, '')

    @staticmethod
    def charge_pressure(state: EnergyState, snap: Snapshot, cfg: dict) -> tuple[float, str]:
        """
        压力测试：价格反复触碰关键价位 → 每次+1次触碰记录
        连续多次测试同一位置不破 → 突破概率大增

        配置项:
          pressure_level:     关键价位
          pressure_band:      判定为"触碰"的带宽百分比（默认0.5%）
          pressure_direction: 'resistance'（上方压力）/ 'support'（下方支撑）
          pressure_hits_threshold: 触碰几次触发（默认3）
        """
        level = cfg.get('pressure_level')
        if level is None:
            return (0, '')

        band_pct = cfg.get('pressure_band', 0.5)
        direction = cfg.get('pressure_direction', 'resistance')
        hits_needed = cfg.get('pressure_hits_threshold', 3)

        band = level * band_pct / 100
        in_band = abs(snap.price - level) <= band

        if in_band:
            state.pressure_hits += 1
            # 每次触碰充能
            charge = 100.0 / hits_needed
            state.pressure_energy = min(MAX_ENERGY,
                                        state.pressure_energy + charge)

        if (state.pressure_hits >= hits_needed
                and 'pressure' not in state.fired_slots):
            state.fired_slots.add('pressure')
            pos = "压力位" if direction == 'resistance' else "支撑位"
            return (state.pressure_energy,
                    f"🔨 压力测试 {state.pressure_hits}次触碰{pos}"
                    f" {level:.2f}（突破/跌破在即）")

        return (state.pressure_energy, '')

    @staticmethod
    def check_resonance(state: EnergyState, cfg: dict) -> str | None:
        """
        综合共振：多个能量槽同时处于高位
        如果 N 个槽都超过阈值 → 共振触发（最强信号）
        """
        threshold_pct = cfg.get('resonance_threshold', 0.6) * MAX_ENERGY
        min_slots = cfg.get('resonance_min_slots', 2)

        slots = {
            '资金': state.fund_energy,
            '量能': state.vol_energy,
            '动能': state.momentum_energy,
            '压力': state.pressure_energy,
        }

        hot = {k: v for k, v in slots.items() if v >= threshold_pct}

        if (len(hot) >= min_slots
                and 'resonance' not in state.fired_slots):
            state.fired_slots.add('resonance')
            detail = '、'.join(f'{k}{v:.0f}%' for k, v in hot.items())
            return f"⚡ 多槽共振！{detail} 同时蓄满，强烈关注"

        return None


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
#  主控类
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

class WatchlistSentry:
    """Watchlist 蓄能哨兵"""

    def __init__(
        self,
        relay_url: str,
        push_func: Callable[[str, str], None],
        base_path: str = '.',
    ):
        self.relay_url = relay_url.rstrip('/')
        self.push = push_func
        self.base_path = base_path
        self._lock = Lock()

        # {code: EnergyState}
        self.states: dict[str, EnergyState] = {}

        # 配置
        self.config: dict = {}
        self.global_cfg: dict = dict(DEFAULT_GLOBAL)

        self._load_config()

    # ── 配置 ────────────────────────────────────────────

    def _strip_comments(self, text: str) -> str:
        """移除 // 注释（简易 JSONC 支持）"""
        return '\n'.join(
            line for line in text.splitlines()
            if not line.strip().startswith('//')
        )

    def _load_config(self):
        for rel in CONFIG_SEARCH_PATHS:
            p = os.path.join(self.base_path, rel)
            if os.path.exists(p):
                try:
                    with open(p, encoding='utf-8') as f:
                        raw = self._strip_comments(f.read())
                    cfg = json.loads(raw)

                    # 提取全局设置
                    g = cfg.pop('_global', {})
                    self.global_cfg.update(g)
                    cfg.pop('_template_说明', None)
                    cfg.pop('_readme', None)

                    self.config = cfg
                    codes = [k for k in cfg if not k.startswith('_')]
                    print(f'[Sentry] 配置加载: {p} ({len(codes)} 只)')
                    return
                except Exception as e:
                    print(f'[Sentry] 配置读取失败: {p}: {e}')

        print('[Sentry] 无 watchlist_triggers 配置，哨兵停用')

    def reload(self):
        """运行中热加载配置"""
        with self._lock:
            self._load_config()
            # 清除不再监控的股票状态
            active = set(k for k in self.config if not k.startswith('_'))
            stale = set(self.states.keys()) - active
            for code in stale:
                del self.states[code]

    # ── 数据获取 ────────────────────────────────────────

    try:
        from jaeger_core import get_config
    except ImportError:
        def get_config(k, d=None): return d
    API_SECRET = get_config('relay_secret', '')

    def _fetch_batch(self, codes: list[str]) -> dict[str, Snapshot]:
        """
        一次 POST /api/snapshot/batch 拉取所有监控股票快照。
        返回 {code: Snapshot} 字典，拉取失败返回空字典。
        """
        if not codes:
            return {}
        try:
            resp = requests.post(
                f'{self.relay_url}/api/snapshot/batch',
                json={'codes': codes},
                headers={'X-Auth-Token': self.API_SECRET},
                timeout=10,
            )
            if resp.status_code != 200:
                print(f'[Sentry] batch 请求失败: HTTP {resp.status_code}')
                return {}
            data = resp.json()
            results = {}
            for code, d in data.items():
                if not isinstance(d, dict) or not d.get('price'):
                    continue
                price = float(d.get('price', 0))
                prev_close = float(d.get('prev_close', 0))
                # 计算涨跌幅
                change_pct = 0.0
                if prev_close > 0:
                    change_pct = (price - prev_close) / prev_close * 100
                results[code] = Snapshot(
                    code=code,
                    name=d.get('name', ''),
                    price=price,
                    prev_close=prev_close,
                    change_pct=change_pct,
                    volume=int(d.get('volume', 0)),
                    amount=float(d.get('amount', 0)),
                    vol_ratio=float(d.get('vol_ratio', 0)),
                    net_inflow=float(d.get('net_inflow', 0)),
                    day_high=float(d.get('high', 0)),
                    day_low=float(d.get('low', 0)),
                    bid1=float(d.get('bid1', 0)),
                    ask1=float(d.get('ask1', 0)),
                    timestamp=time.time(),
                )
            return results
        except Exception as e:
            print(f'[Sentry] batch 拉取失败: {e}')
            return {}

    # ── 自然衰减 ────────────────────────────────────────

    def _decay(self, state: EnergyState):
        """每轮自然衰减——没有新刺激，能量缓慢消退"""
        rate = 1 - self.global_cfg['decay_rate']
        state.fund_energy *= rate
        state.vol_energy *= rate
        state.momentum_energy *= rate
        state.pressure_energy *= rate

    # ── 冷却判定 ────────────────────────────────────────

    def _in_cooldown(self, state: EnergyState) -> bool:
        if state.last_push_ts == 0:
            return False
        elapsed = time.time() - state.last_push_ts
        return elapsed < self.global_cfg['cooldown_min'] * 60

    # ── 主循环入口 ──────────────────────────────────────

    def tick(self):
        """
        每轮心跳调用一次。
        一次批量拉取 → 逐只充能/衰减 → 检查触发 → 推送
        """
        if not self.config:
            return

        # ── 批量拉取所有监控股票 ──
        codes = [c for c in self.config if not c.startswith('_')]
        snapshots = self._fetch_batch(codes)
        if not snapshots:
            return

        for code, stock_cfg in self.config.items():
            if code.startswith('_'):
                continue

            snap = snapshots.get(code)
            if snap is None:
                continue

            with self._lock:
                # 初始化状态
                if code not in self.states:
                    self.states[code] = EnergyState(
                        prev_net_inflow=snap.net_inflow,
                        prev_volume=snap.volume,
                        prev_price=snap.price,
                    )

                state = self.states[code]

                # 冷却中 → 只更新数据，不判定
                if self._in_cooldown(state):
                    state.prev_net_inflow = snap.net_inflow
                    state.prev_volume = snap.volume
                    state.prev_price = snap.price
                    self._decay(state)
                    continue

                # ── 自然衰减 ──
                self._decay(state)

                # ── 四槽充能 ──
                alerts = []

                _, msg = EnergyEngine.charge_fund(state, snap, stock_cfg)
                if msg:
                    alerts.append(msg)

                _, msg = EnergyEngine.charge_volume(state, snap, stock_cfg)
                if msg:
                    alerts.append(msg)

                _, msg = EnergyEngine.charge_momentum(state, snap, stock_cfg)
                if msg:
                    alerts.append(msg)

                _, msg = EnergyEngine.charge_pressure(state, snap, stock_cfg)
                if msg:
                    alerts.append(msg)

                # ── 共振检测 ──
                res = EnergyEngine.check_resonance(state, self.global_cfg)
                if res:
                    alerts.insert(0, res)  # 共振是最强信号，放最前

                # ── 推送 ──
                if alerts:
                    name = stock_cfg.get('name', code)
                    title = f'🎯 {name}({code}) 蓄能触发'

                    # 组装能量条状态
                    bar = self._format_energy_bar(state)
                    body = '\n'.join(alerts) + '\n\n' + bar
                    body += f'\n现价 {snap.price:.2f}  涨跌 {snap.change_pct:+.2f}%'

                    self.push(title, body)

                    state.last_push_ts = time.time()
                    state.push_count_today += 1

    # ── 能量条可视化 ────────────────────────────────────

    @staticmethod
    def _format_energy_bar(state: EnergyState) -> str:
        """生成文本能量条"""
        def bar(val, label):
            filled = int(val / MAX_ENERGY * 10)
            empty = 10 - filled
            return f'{label} [{"█" * filled}{"░" * empty}] {val:.0f}%'

        return '\n'.join([
            bar(state.fund_energy,     '资金'),
            bar(state.vol_energy,      '量能'),
            bar(state.momentum_energy, '动能'),
            bar(state.pressure_energy, '压力'),
        ])

    # ── 状态查询（供日志/调试） ─────────────────────────

    def snapshot_all(self) -> dict:
        """导出所有股票的当前能量状态"""
        result = {}
        for code, state in self.states.items():
            name = self.config.get(code, {}).get('name', code)
            result[code] = {
                'name': name,
                'fund': round(state.fund_energy, 1),
                'vol': round(state.vol_energy, 1),
                'momentum': round(state.momentum_energy, 1),
                'pressure': round(state.pressure_energy, 1),
                'pressure_hits': state.pressure_hits,
                'push_count': state.push_count_today,
            }
        return result

    def dump_status(self) -> str:
        """打印当前所有能量状态（用于日志）"""
        lines = ['[Sentry] 能量状态快照:']
        for code, info in self.snapshot_all().items():
            lines.append(
                f"  {info['name']}({code}): "
                f"资金={info['fund']:.0f} 量能={info['vol']:.0f} "
                f"动能={info['momentum']:.0f} 压力={info['pressure']:.0f}"
                f"(×{info['pressure_hits']})"
            )
        return '\n'.join(lines)

    # ── 日切重置 ────────────────────────────────────────

    def reset_daily(self):
        """盘后调用，清空所有能量状态"""
        with self._lock:
            self.states.clear()
            print('[Sentry] 日切重置完成')


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
#  独立测试入口
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

if __name__ == '__main__':
    def mock_push(title, body):
        print(f'\n{"="*50}')
        print(f'📬 {title}')
        print(body)
        print(f'{"="*50}\n')

    sentry = WatchlistSentry(
        relay_url='http://127.0.0.1:5088',
        push_func=mock_push,
        base_path='.',
    )

    print('哨兵已启动，Ctrl+C 退出')
    print(sentry.dump_status())

    try:
        while True:
            sentry.tick()
            print(f'[{datetime.now().strftime("%H:%M:%S")}] tick '
                  + sentry.dump_status().split('\n', 1)[-1][:120])
            time.sleep(120)
    except KeyboardInterrupt:
        print('\n哨兵停止')
