"""
jaeger_sentinel_alerts.py
═══════════════════════════════════════════════════════════════
Sentinel 增强告警模块 V1.0
新增13个高价值监控条件，无侵入式嵌入 jaeger_sentinel.py

告警分级说明：
  URGENT  → 立即推送，走紧急通道
  RED     → 高优先，本轮触发即推
  YELLOW  → 中优先，资金确认后推
  GREEN   → 提示性，汇入定期汇总

新增告警一览：
  F1  FUND_DIVERGE        资金流背离（价涨主力偷跑）
  F2  FUND_CONT_OUT       连续3轮主力净流出
  F3  BIG_BUY_ORDER       外盘占比暴增（大单扫货）
  P1  LIMIT_WARN_UP       涨停预警（涨幅≥8%）
  P2  LIMIT_WARN_DOWN     跌停预警（跌幅≤-7%）
  P3  NEAR_COST           股价回踩成本价（±1.5%）
  P4  TARGET_50PCT        盈利达目标的50%（提示移动止损）
  V1  VOL_SURGE           单日放量（>昨日2倍）
  V2  VOL_PRICE_DIVERGE   量价背离（价创新高但量萎缩）
  V3  VOL_DRY_UP          连续缩量预警（连续3日量能萎缩>40%）
  B1  TAIL_ACTION         尾盘异动（14:45后涨跌>2%）
  B2  ORDER_IMBALANCE     委买卖严重失衡（比值>2.5或<0.4）
  M1  POSITION_TIMEOUT    持仓超时卡仓（≥5日未达目标10%）
═══════════════════════════════════════════════════════════════
"""

import datetime
import collections
from typing import Optional

# ══════════════════════════════════════════════════════
# 告警阈值配置（可按需调整）
# ══════════════════════════════════════════════════════
CFG_ALERTS = {
    # 资金流背离：价格涨幅 >= X% 且主力同步净流出 >= Y万
    'FUND_DIVERGE_PCT':      2.0,    # 价格上涨幅度阈值（%）
    'FUND_DIVERGE_OUT_WAN':  300.0,  # 同期主力净流出阈值（万元）

    # 连续净流出：连续N轮都是主力净流出
    'FUND_CONT_OUT_ROUNDS':  3,      # 连续轮次

    # 外盘暴增：买入委量占总委量比例
    'BIG_BUY_ORDER_PCT':     65.0,   # 外盘占比（%），超过视为大单扫货

    # 涨跌停预警
    'LIMIT_WARN_UP_PCT':     8.0,    # 涨幅预警（%）
    'LIMIT_WARN_DOWN_PCT':  -7.0,    # 跌幅预警（%）

    # 成本价预警：偏离成本价 <= X%（双向）
    'NEAR_COST_PCT':         1.5,

    # 目标50%：盈利空间已走完的比例
    'TARGET_50PCT_RATIO':    0.5,

    # 放量倍数：当日量 / 昨日量
    'VOL_SURGE_RATIO':       2.0,

    # 量价背离：价格创N日新高但成交量比均量低X%
    'VOL_DIVERGE_HIGH_DAYS': 5,      # 价格新高的观察窗口（日）
    'VOL_DIVERGE_LOW_PCT':   30.0,   # 量比均量低多少视为萎缩（%）

    # 连续缩量：连续N日成交量相比前一日萎缩X%
    'VOL_DRY_UP_DAYS':       3,
    'VOL_DRY_UP_PCT':        25.0,   # 每日缩量幅度（%）

    # 尾盘异动：14:45后涨跌幅绝对值
    'TAIL_ACTION_PCT':       2.0,
    'TAIL_ACTION_HOUR':      14,
    'TAIL_ACTION_MINUTE':    45,

    # 委买卖失衡
    'ORDER_IMBALANCE_HIGH':  2.5,    # 委买/委卖 > 此值 = 强势吸筹
    'ORDER_IMBALANCE_LOW':   0.4,    # 委买/委卖 < 此值 = 主动砸盘

    # 持仓超时：持仓N个交易日，盈利不足目标的X%
    'POSITION_TIMEOUT_DAYS': 5,
    'POSITION_TIMEOUT_GAIN': 0.10,   # 目标价盈利空间的10%
}


# ══════════════════════════════════════════════════════
# 历史数据缓存（每只股票独立滚动窗口）
# ══════════════════════════════════════════════════════
class AlertHistoryCache:
    """
    轻量级历史缓存。
    每只股票维护：
      - price_history:    最近N个轮询的收盘价列表
      - volume_history:   最近N个交易日的成交量（日级，盘中取当日累计）
      - main_net_history: 最近N轮的主力净流入列表
      - tail_price_ref:   当天14:45时的价格基准（用于尾盘异动）
      - push_cooldowns:   各告警类型的冷却时间戳
    """
    WINDOW = 10  # 滚动窗口大小

    def __init__(self):
        # deque 自动丢弃旧数据
        self.price_history  = collections.defaultdict(lambda: collections.deque(maxlen=self.WINDOW))
        self.volume_history = collections.defaultdict(lambda: collections.deque(maxlen=self.WINDOW))
        self.main_net_hist  = collections.defaultdict(lambda: collections.deque(maxlen=6))
        self.tail_ref       = {}          # code → {'price': float, 'date': str}
        self._cooldowns     = {}          # (code, alert_id) → timestamp

        # 持仓超时：记录首次见到持仓的时间
        self.first_seen     = {}          # code → datetime

        # 连续缩量日计数（日级）
        self.prev_day_vol   = {}          # code → 昨日成交量
        self.dry_up_count   = collections.defaultdict(int)  # code → 连续缩量天数

    def update(self, code: str, snap: dict, ff: Optional[dict]):
        """每轮轮询时调用，更新缓存"""
        price  = float(snap.get('price', 0) or 0)
        volume = float(snap.get('volume', 0) or 0)

        if price > 0:
            self.price_history[code].append(price)
        if volume > 0:
            self.volume_history[code].append(volume)

        if ff:
            mn = float(ff.get('main_net', 0) or 0)
            self.main_net_hist[code].append(mn)

        # 记录首次见到时间（用于超时判断）
        if code not in self.first_seen:
            self.first_seen[code] = datetime.datetime.now()

        # 尾盘基准：14:45 时记一次价格
        now = datetime.datetime.now()
        today_str = now.strftime('%Y%m%d')
        tail_cfg_h = CFG_ALERTS['TAIL_ACTION_HOUR']
        tail_cfg_m = CFG_ALERTS['TAIL_ACTION_MINUTE']
        if now.hour == tail_cfg_h and now.minute == tail_cfg_m:
            existing = self.tail_ref.get(code, {})
            if existing.get('date') != today_str:
                self.tail_ref[code] = {'price': price, 'date': today_str}

    def in_cooldown(self, code: str, alert_id: str, cooldown_sec: int = 600) -> bool:
        key = (code, alert_id)
        last = self._cooldowns.get(key, 0)
        import time
        return (time.time() - last) < cooldown_sec

    def set_cooldown(self, code: str, alert_id: str):
        import time
        self._cooldowns[(code, alert_id)] = time.time()

    def get_prices(self, code: str) -> list:
        return list(self.price_history[code])

    def get_volumes(self, code: str) -> list:
        return list(self.volume_history[code])

    def get_main_nets(self, code: str) -> list:
        return list(self.main_net_hist[code])


# ══════════════════════════════════════════════════════
# 核心：增强告警检查函数
# 返回格式与原有告警一致：
#   (alert_id, 标题, 详情, 优先级)
# ══════════════════════════════════════════════════════

def check_enhanced_alerts(
    code: str,
    tc: str,
    snap: dict,
    ff: Optional[dict],
    pos: Optional[dict],      # 持仓信息，None表示关注股
    hist: AlertHistoryCache,
    circ_wan: float = 0,
) -> list:
    """
    统一入口，返回所有触发的增强告警列表。
    在主循环的 for snap in snapshots 里调用。
    """
    alerts = []
    price   = float(snap.get('price', 0) or 0)
    pre     = float(snap.get('pre_close', 0) or 0)
    pct     = (price - pre) / pre * 100 if pre > 0 else 0
    volume  = float(snap.get('volume', 0) or 0)
    buy_vol = float(snap.get('buy_vol', 0) or 0)
    sell_vol= float(snap.get('sell_vol', 0) or 0)

    # ── F1: 资金流背离 ─────────────────────────────────
    alerts += _check_fund_diverge(code, pct, ff, hist)

    # ── F2: 连续主力净流出 ─────────────────────────────
    alerts += _check_fund_cont_out(code, ff, hist)

    # ── F3: 外盘占比暴增（大单扫货信号）─────────────────
    alerts += _check_big_buy_order(code, buy_vol, sell_vol, hist)

    # ── P1/P2: 涨跌停预警 ─────────────────────────────
    alerts += _check_limit_warn(code, pct, hist)

    if pos is not None:
        buy_price = float(pos.get('buy_price', 0) or 0)
        stop_loss = float(pos.get('stop_loss', 0) or 0)
        target    = float(pos.get('target', 0) or 0)

        # ── P3: 回踩成本价 ───────────────────────────────
        alerts += _check_near_cost(code, price, buy_price, hist)

        # ── P4: 盈利达目标50% ────────────────────────────
        alerts += _check_target_50pct(code, price, buy_price, target, hist)

        # ── M1: 持仓超时 ────────────────────────────────
        alerts += _check_position_timeout(code, price, buy_price, target, pos, hist)

    # ── V1: 单日放量 ──────────────────────────────────
    alerts += _check_vol_surge(code, volume, hist)

    # ── V2: 量价背离 ──────────────────────────────────
    alerts += _check_vol_price_diverge(code, price, volume, hist)

    # ── V3: 连续缩量 ──────────────────────────────────
    alerts += _check_vol_dry_up(code, volume, hist)

    # ── B1: 尾盘异动 ──────────────────────────────────
    alerts += _check_tail_action(code, price, hist)

    # ── B2: 委买卖失衡 ────────────────────────────────
    alerts += _check_order_imbalance(code, buy_vol, sell_vol, hist)

    return alerts


# ══════════════════════════════════════════════════════
# 各告警具体实现
# ══════════════════════════════════════════════════════

def _check_fund_diverge(code, pct, ff, hist: AlertHistoryCache):
    """F1: 资金流背离 — 价格涨但主力同时在偷跑"""
    if hist.in_cooldown(code, 'F1', 900): return []
    if not ff: return []
    mn = float(ff.get('main_net', 0) or 0)
    thres_pct = CFG_ALERTS['FUND_DIVERGE_PCT']
    thres_out = CFG_ALERTS['FUND_DIVERGE_OUT_WAN']
    if pct >= thres_pct and mn <= -thres_out:
        hist.set_cooldown(code, 'F1')
        return [('F1', '⚠️资金流背离',
                 f"股价涨{pct:+.1f}%，但主力同步净流出{abs(mn):.0f}万 ── 疑似边拉边出",
                 'RED')]
    return []


def _check_fund_cont_out(code, ff, hist: AlertHistoryCache):
    """F2: 连续N轮主力净流出"""
    if hist.in_cooldown(code, 'F2', 1800): return []
    nets = hist.get_main_nets(code)
    n = CFG_ALERTS['FUND_CONT_OUT_ROUNDS']
    if len(nets) >= n and all(v < -100 for v in nets[-n:]):
        total = sum(nets[-n:])
        hist.set_cooldown(code, 'F2')
        return [('F2', '📉连续主力出逃',
                 f"连续{n}轮主力净流出，合计{total:.0f}万 ── 持续抛压",
                 'YELLOW')]
    return []


def _check_big_buy_order(code, buy_vol, sell_vol, hist: AlertHistoryCache):
    """F3: 外盘占比暴增 — 大单主动买入信号"""
    if hist.in_cooldown(code, 'F3', 600): return []
    total = buy_vol + sell_vol
    if total <= 0: return []
    buy_pct = buy_vol / total * 100
    thres = CFG_ALERTS['BIG_BUY_ORDER_PCT']
    if buy_pct >= thres:
        hist.set_cooldown(code, 'F3')
        return [('F3', '🚀大单扫货',
                 f"外盘占比{buy_pct:.1f}% (>{thres}%)，主动买入强势",
                 'GREEN')]
    return []



def _get_limit_pct(code: str) -> float:
    """根据股票代码判断涨跌停幅度: 创业板(300/301)/科创板(688/689)=20%, 主板=10%"""
    c = str(code).split(".")[0]
    if c.startswith("300") or c.startswith("301") or c.startswith("688") or c.startswith("689"):
        return 20.0
    return 10.0


def _check_limit_warn(code, pct, hist: AlertHistoryCache):
    """P1/P2: 涨跌停预警（动态适配创业板/科创板20%、主板10%）"""
    alerts = []
    limit_pct = _get_limit_pct(code)
    up_thres   = limit_pct * 0.8   # 涨停幅度的80%时预警
    down_thres = -limit_pct * 0.7  # 跌停幅度的70%时预警

    if pct >= up_thres and not hist.in_cooldown(code, 'P1', 600):
        hist.set_cooldown(code, 'P1')
        alerts.append(('P1', f'🔥涨停预警',
                        f"涨幅已达{pct:+.1f}%（涨停{limit_pct:.0f}%），接近涨停板，注意封板或开板时机",
                        'RED'))

    if pct <= down_thres and not hist.in_cooldown(code, 'P2', 600):
        hist.set_cooldown(code, 'P2')
        alerts.append(('P2', '🚨跌停预警',
                        f"跌幅已达{pct:+.1f}%（跌停{limit_pct:.0f}%），接近跌停板，及时评估是否止损",
                        'URGENT'))
    return alerts


def _check_near_cost(code, price, buy_price, hist: AlertHistoryCache):
    """P3: 股价回踩成本价"""
    if buy_price <= 0: return []
    if hist.in_cooldown(code, 'P3', 1800): return []
    diff_pct = abs(price - buy_price) / buy_price * 100
    thres = CFG_ALERTS['NEAR_COST_PCT']
    if diff_pct <= thres:
        direction = '上方' if price >= buy_price else '下方'
        hist.set_cooldown(code, 'P3')
        return [('P3', '⚖️成本价附近',
                 f"现价{price:.2f}在成本价{buy_price:.2f}{direction}{diff_pct:.1f}%以内，关注方向选择",
                 'YELLOW')]
    return []


def _check_target_50pct(code, price, buy_price, target, hist: AlertHistoryCache):
    """P4: 盈利已达目标价空间的50%，提示移动止损"""
    if buy_price <= 0 or target <= buy_price: return []
    if hist.in_cooldown(code, 'P4', 3600): return []
    total_space = target - buy_price
    current_gain = price - buy_price
    ratio = CFG_ALERTS['TARGET_50PCT_RATIO']
    if current_gain >= total_space * ratio:
        gain_pct = current_gain / buy_price * 100
        hist.set_cooldown(code, 'P4')
        return [('P4', '🎯盈利保护提醒',
                 f"盈利{gain_pct:+.1f}%，已走完目标空间的{current_gain/total_space*100:.0f}%"
                 f" ── 建议将止损上移锁定利润",
                 'GREEN')]
    return []


def _check_vol_surge(code, volume, hist: AlertHistoryCache):
    """V1: 单日放量异常（相比当日前期均量）"""
    if hist.in_cooldown(code, 'V1', 3600): return []
    vols = hist.get_volumes(code)
    if len(vols) < 3: return []
    # 用前3~8个点的均值作基准（排除当前点）
    baseline_vols = vols[:-1][-7:]
    avg = sum(baseline_vols) / len(baseline_vols) if baseline_vols else 0
    ratio = CFG_ALERTS['VOL_SURGE_RATIO']
    if avg > 0 and volume >= avg * ratio:
        multiple = volume / avg
        hist.set_cooldown(code, 'V1')
        return [('V1', f'📊放量{multiple:.1f}倍',
                 f"当前成交量{volume/10000:.1f}万手，是近期均量的{multiple:.1f}倍 ── 异常活跃",
                 'YELLOW')]
    return []


def _check_vol_price_diverge(code, price, volume, hist: AlertHistoryCache):
    """V2: 量价背离 — 价格创近N日新高但量能萎缩"""
    if hist.in_cooldown(code, 'V2', 1800): return []
    prices = hist.get_prices(code)
    vols   = hist.get_volumes(code)
    n = CFG_ALERTS['VOL_DIVERGE_HIGH_DAYS']
    low_pct = CFG_ALERTS['VOL_DIVERGE_LOW_PCT']
    if len(prices) < n or len(vols) < n: return []

    is_new_high = price >= max(prices[-n:])
    avg_vol = sum(vols[-n:]) / n
    if is_new_high and avg_vol > 0 and volume <= avg_vol * (1 - low_pct / 100):
        hist.set_cooldown(code, 'V2')
        return [('V2', '⚠️量价背离',
                 f"价格创{n}日新高{price:.2f}，但量能仅{volume/10000:.1f}万手"
                 f"（均量{avg_vol/10000:.1f}万手）── 上涨缺乏支撑",
                 'RED')]
    return []


def _check_vol_dry_up(code, volume, hist: AlertHistoryCache):
    """V3: 连续缩量预警"""
    if hist.in_cooldown(code, 'V3', 7200): return []
    vols = hist.get_volumes(code)
    n = CFG_ALERTS['VOL_DRY_UP_DAYS']
    thres = CFG_ALERTS['VOL_DRY_UP_PCT'] / 100
    if len(vols) < n + 1: return []

    # 检查最近n个点是否每次都比前一个少
    recent = vols[-(n+1):]
    continuous = all(
        recent[i] <= recent[i-1] * (1 - thres)
        for i in range(1, len(recent))
    )
    if continuous:
        shrink_pct = (1 - recent[-1] / recent[0]) * 100
        hist.set_cooldown(code, 'V3')
        return [('V3', '📉连续缩量',
                 f"连续{n}个周期量能萎缩，累计萎缩{shrink_pct:.0f}% ── 市场失去兴趣",
                 'YELLOW')]
    return []


def _check_tail_action(code, price, hist: AlertHistoryCache):
    """B1: 尾盘异动 — 14:45后价格大幅变动"""
    now = datetime.datetime.now()
    h = CFG_ALERTS['TAIL_ACTION_HOUR']
    m = CFG_ALERTS['TAIL_ACTION_MINUTE']
    if now.hour < h or (now.hour == h and now.minute < m): return []
    if now.hour >= 15: return []

    if hist.in_cooldown(code, 'B1', 600): return []

    ref = hist.tail_ref.get(code)
    if not ref: return []
    today_str = now.strftime('%Y%m%d')
    if ref.get('date') != today_str: return []

    ref_price = ref.get('price', 0)
    if ref_price <= 0: return []

    diff_pct = (price - ref_price) / ref_price * 100
    thres = CFG_ALERTS['TAIL_ACTION_PCT']
    if abs(diff_pct) >= thres:
        direction = '拉升' if diff_pct > 0 else '砸盘'
        icon = '🚀' if diff_pct > 0 else '🔨'
        hist.set_cooldown(code, 'B1')
        return [('B1', f'{icon}尾盘{direction}',
                 f"14:45后价格{diff_pct:+.1f}%，机构在收盘前主动{direction}"
                 f" ── 预示明日方向",
                 'RED')]
    return []


def _check_order_imbalance(code, buy_vol, sell_vol, hist: AlertHistoryCache):
    """B2: 委买卖严重失衡"""
    if hist.in_cooldown(code, 'B2', 600): return []
    if sell_vol <= 0 or buy_vol <= 0: return []
    ratio = buy_vol / sell_vol
    hi = CFG_ALERTS['ORDER_IMBALANCE_HIGH']
    lo = CFG_ALERTS['ORDER_IMBALANCE_LOW']

    if ratio >= hi:
        hist.set_cooldown(code, 'B2')
        return [('B2', '💪委买强势',
                 f"委买/委卖={ratio:.2f}（>{hi}），主动买入力度极强",
                 'GREEN')]
    if ratio <= lo:
        hist.set_cooldown(code, 'B2')
        return [('B2', '🔻委卖压制',
                 f"委买/委卖={ratio:.2f}（<{lo}），主动抛售力度极强",
                 'RED')]
    return []


def _check_position_timeout(code, price, buy_price, target, pos, hist: AlertHistoryCache):
    """M1: 持仓超时卡仓提醒"""
    if hist.in_cooldown(code, 'M1', 7200): return []
    first = hist.first_seen.get(code)
    if not first: return []

    # 简单用小时换算交易日（约6小时/日）
    elapsed_hours = (datetime.datetime.now() - first).total_seconds() / 3600
    timeout_days  = CFG_ALERTS['POSITION_TIMEOUT_DAYS']
    if elapsed_hours < timeout_days * 6: return []

    if buy_price <= 0 or target <= buy_price: return []
    total_space = target - buy_price
    current_gain = price - buy_price
    min_gain = total_space * CFG_ALERTS['POSITION_TIMEOUT_GAIN']

    if current_gain < min_gain:
        pct_done = current_gain / total_space * 100 if total_space > 0 else 0
        hist.set_cooldown(code, 'M1')
        return [('M1', '⏰卡仓预警',
                 f"持仓约{timeout_days}日，目标完成度{pct_done:.0f}%"
                 f"（现价{price:.2f}/目标{target:.2f}）── 建议重新评估持有逻辑",
                 'YELLOW')]
    return []


# ══════════════════════════════════════════════════════
# 工具函数
# ══════════════════════════════════════════════════════

def format_enhanced_alert(alert: tuple, name: str, tc: str, snap: dict) -> str:
    """将增强告警格式化为推送消息体"""
    alert_id, title, detail, level = alert
    price = float(snap.get('price', 0) or 0)
    pre   = float(snap.get('pre_close', 0) or 0)
    pct   = (price - pre) / pre * 100 if pre > 0 else 0
    icon  = {'URGENT': '🚨', 'RED': '🔴', 'YELLOW': '🟡', 'GREEN': '🟢'}.get(level, '⚪')
    now_s = datetime.datetime.now().strftime('%H:%M')

    lines = [
        f"## {title}",
        f"**{name}** ({tc})  {now_s}",
        f"{'🟢' if pct > 0 else '🔴'} 现价:{price:.2f} | {pct:+.1f}%",
        f"",
        f"{icon} {detail}",
    ]
    return '\n'.join(lines)


def is_priority_enough_to_push_now(level: str) -> bool:
    """判断是否立即推送还是汇入汇总"""
    return level in ('URGENT', 'RED')


# ══════════════════════════════════════════════════════════
# V9 新增告警：M2 融资突然大幅流出（持仓保护）
# ══════════════════════════════════════════════════════════

_margin_cache_v9: dict = {}   # ts_code -> list of rzye values


def check_margin_outflow_alert(
    code: str,
    ts_code: str,
    pos: dict,
    hist,
) -> list:
    """
    M2: 融资余额单日突然大幅减少（可能是主力撤退先兆）
    触发条件：
      - 仅对持仓股触发
      - 当日融资余额 < 前日 × 0.90（单日净减>10%）
      - 1天冷却（避免重复告警）
    数据来源：Tushare margin_detail（T+1，盘后定时注入）
    """
    if pos is None:
        return []

    cache = _margin_cache_v9.setdefault(code, [])
    if len(cache) < 2:
        return []

    prev_rzye = cache[-2]
    curr_rzye = cache[-1]
    if prev_rzye <= 0:
        return []

    change_pct = (curr_rzye - prev_rzye) / prev_rzye
    if change_pct > -0.10:
        return []

    if hist.in_cooldown(code, 'M2_MARGIN_OUTFLOW', cooldown_sec=86400):
        return []
    hist.set_cooldown(code, 'M2_MARGIN_OUTFLOW')

    entry_price = float(pos.get('buy_price', 0) or 0)
    curr_close  = float(pos.get('current_price', entry_price) or entry_price)
    pnl_pct     = (curr_close - entry_price) / entry_price * 100 if entry_price > 0 else 0

    return [(
        'M2_MARGIN_OUTFLOW',
        f"⚠️ 融资突然大幅流出 {code}",
        (f"融资余额单日下降 {change_pct:.1%}"
         f"（{prev_rzye:.0f}→{curr_rzye:.0f}万）\n"
         f"当前持仓盈亏: {pnl_pct:+.1f}%\n"
         f"建议检查是否有散户强平或主力撤退信号"),
        'YELLOW',
    )]


def update_margin_v9(code: str, rzye: float):
    """由外部定期注入最新融资余额（单位：万元）"""
    cache = _margin_cache_v9.setdefault(code, [])
    cache.append(rzye)
    if len(cache) > 5:
        _margin_cache_v9[code] = cache[-5:]
