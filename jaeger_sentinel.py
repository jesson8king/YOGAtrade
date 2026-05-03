#!/usr/bin/env python3
# -*- coding: utf-8 -*-


# ── V8.2 三项增强模块（已内联，原 jaeger_sentinel_v82.py）──────
# MERGED: jaeger_sentinel_v82.py → jaeger_sentinel.py (2026-03-17)
_V82_LOADED = True  # 内联后永远可用

"""
jaeger_sentinel_v82.py — Sentinel V8.2 三项增强模块
══════════════════════════════════════════════════════════════
改进一：动态止盈线跟踪（TrailingStopEngine）
  · 盈利达目标空间30% → 止损自动上移至成本价（保本）
  · 盈利达目标空间60% → 止损上移至成本价+1/3空间
  · 盈利达目标空间80% → 推送减仓一半建议
  · 创持仓期新高后回落3% → 推送高位回落警告
  · 所有动作只推送一次（状态持久化防重复）

改进二：盘前竞价预判（PreMarketEngine）
  · 09:15~09:25 触发，读取竞价实时快照
  · 判断竞价量能（vs昨日成交量）、竞价方向、委买卖比
  · 结合 regime_today.json 给出今日操作建议
  · 09:25推送"开盘预判"微信，开盘前15分钟就有决策依据

改进三：市场环境滤网（RegimeFilter）
  · 每轮轮询前读取 regime_today.json
  · BULL_WEAK/BULL_STRONG → 正常监控，动态调整告警阈值
  · NEUTRAL/RANGE → 收紧止损告警阈值，提高资金流出敏感度
  · BEAR/PANIC → 止损告警阈值归零（任何下跌都紧急推送），
                  同时推送"当前市场不适合持仓"的主动提醒

全部基于现有两个数据源：
  · relay_server snapshot/fundflow（实时）
  · regime_today.json（每日8:30已生成）
══════════════════════════════════════════════════════════════
"""

from watchlist_sentry import WatchlistSentry
try:
    from jaeger_news_radar import NewsRadar
    _RADAR_LOADED = True
except ImportError as _re:
    _RADAR_LOADED = False
    try:
        log(f"NewsRadar 未加载 (可选): {_re}", 'WARN')
    except NameError:
        print(f"[WARN] NewsRadar 未加载 (可选): {_re}")
import os
import fcntl
import json
import datetime
import time
from typing import Optional

# ══════════════════════════════════════════════════════════════
# 配置
# ══════════════════════════════════════════════════════════════

BASE_PATH  = '/Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base'
TRACK_PATH = os.path.join(BASE_PATH, 'track')

# 动态止盈阈值
TRAIL_CFG = {
    'breakeven_ratio':   0.30,   # 盈利达目标空间30%时移止损到成本价
    'partial_ratio':     0.60,   # 盈利达目标空间60%时移止损到1/3利润
    'reduce_ratio':      0.80,   # 盈利达目标空间80%时推送减仓建议
    'pullback_pct':      3.0,    # 创新高后回落X%触发高位回落警告
}

# 盘前竞价判断阈值
PRE_CFG = {
    'auction_start_hour':   9,
    'auction_start_minute': 15,
    'auction_end_hour':     9,
    'auction_end_minute':   25,
    'push_hour':            9,
    'push_minute':          24,   # 9:24推送（开盘前6分钟）
    'vol_strong_ratio':     1.5,  # 竞价量 > 昨日量X% = 强势
    'vol_weak_ratio':       0.3,  # 竞价量 < 昨日量X% = 冷清
    'buy_strong_pct':       60.0, # 外盘占比 > X% = 多头竞价
    'sell_strong_pct':      60.0, # 内盘占比 > X% = 空头竞价
}

# 市场环境滤网参数
REGIME_CFG = {
    # 各体制下止损触发的宽容度乘数（1.0=正常，<1=更严格）
    'BULL_STRONG': {'stop_mult': 1.0, 'fund_mult': 1.0, 'active': True},
    'BULL_WEAK':   {'stop_mult': 1.0, 'fund_mult': 1.0, 'active': True},
    'NEUTRAL':     {'stop_mult': 0.8, 'fund_mult': 0.8, 'active': True},
    'RANGE':       {'stop_mult': 0.7, 'fund_mult': 0.7, 'active': True},
    'BEAR':        {'stop_mult': 0.5, 'fund_mult': 0.5, 'active': True,
                    'warn_holding': True},
    'PANIC':       {'stop_mult': 0.3, 'fund_mult': 0.3, 'active': True,
                    'warn_holding': True, 'emergency': True},
}


# ══════════════════════════════════════════════════════════════
# 工具函数
# ══════════════════════════════════════════════════════════════

def _safe_read(path: str, default=None):
    try:
        with open(path, encoding='utf-8') as f:
            return json.load(f)
    except Exception:
        return default

def _safe_write(path: str, data: dict):
    tmp = path + '.tmp'
    try:
        os.makedirs(os.path.dirname(path) or '.', exist_ok=True)
        with open(tmp, 'w', encoding='utf-8') as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        os.replace(tmp, path)
        return True
    except Exception:
        return False

def _now() -> datetime.datetime:
    return datetime.datetime.now()

def _today() -> str:
    return _now().strftime('%Y%m%d')

def _fmt_amount(wan: float) -> str:
    """万元格式化"""
    if abs(wan) >= 10000:
        return f"{wan/10000:.1f}亿"
    return f"{wan:.0f}万"


# ══════════════════════════════════════════════════════════════
# 改进一：动态止盈线跟踪
# ══════════════════════════════════════════════════════════════

class TrailingStopEngine:
    """
    每轮轮询时调用 check()，根据当前盈利情况：
      · 决定是否需要上移止损
      · 决定是否推送减仓建议
      · 追踪持仓期高点，发现高位回落时预警

    状态持久化到 track/trailing_state.json，防止重启后重复推送。
    """

    STATE_FILE = os.path.join(TRACK_PATH, 'trailing_state.json')

    def __init__(self):
        self._state = _safe_read(self.STATE_FILE, {}) or {}
        self._save()

    def _save(self):
        _safe_write(self.STATE_FILE, self._state)

    def _get(self, code: str) -> dict:
        return self._state.get(code, {})

    def _set(self, code: str, key: str, val):
        if code not in self._state:
            self._state[code] = {}
        self._state[code][key] = val
        self._save()

    def reset_position(self, code: str):
        """新建持仓时重置该股的跟踪状态"""
        self._state[code] = {
            'peak_price':       0.0,
            'breakeven_pushed': False,
            'partial_pushed':   False,
            'reduce_pushed':    False,
            'pullback_pushed':  False,
            'date':             _today(),
        }
        self._save()

    def check(
        self,
        code: str,
        tc: str,
        name: str,
        snap: dict,
        pos: dict,
    ) -> list:
        """
        返回需要推送的告警列表，格式：
          (alert_id, title, body, level)
        """
        price      = float(snap.get('price', 0) or 0)
        buy_price  = float(pos.get('buy_price', 0) or 0)
        target     = float(pos.get('target', 0) or 0)
        stop_loss  = float(pos.get('stop_loss', 0) or 0)

        if price <= 0 or buy_price <= 0 or target <= buy_price:
            return []

        alerts = []
        total_space   = target - buy_price
        current_gain  = price - buy_price
        gain_ratio    = current_gain / total_space  # 目标完成比例
        gain_pct      = current_gain / buy_price * 100

        st = self._get(code)

        # ── 更新持仓期最高价 ─────────────────────────────────
        peak = float(st.get('peak_price', 0) or 0)
        if price > peak:
            peak = price
            self._set(code, 'peak_price', peak)

        # ── 止损上移到成本价（保本）────────────────────────────
        if (gain_ratio >= TRAIL_CFG['breakeven_ratio']
                and not st.get('breakeven_pushed')
                and stop_loss < buy_price):
            self._set(code, 'breakeven_pushed', True)
            body = (
                f"## 🔒 建议移动止损至成本价\n"
                f"**{name}** ({tc})\n\n"
                f"现价 **{price:.2f}**，盈利 **{gain_pct:+.1f}%**\n"
                f"已走完目标空间的 **{gain_ratio*100:.0f}%**\n\n"
                f"📌 建议：将止损从 {stop_loss:.2f} 上移至成本价 **{buy_price:.2f}**\n"
                f"→ 锁定保本，后续任何回落不再亏损"
            )
            alerts.append(('TS1', '🔒移止损至保本', body, 'GREEN'))

        # ── 止损上移到1/3利润处 ──────────────────────────────
        if (gain_ratio >= TRAIL_CFG['partial_ratio']
                and not st.get('partial_pushed')):
            self._set(code, 'partial_pushed', True)
            new_stop = round(buy_price + total_space / 3, 2)
            body = (
                f"## 📈 建议上移止损锁定利润\n"
                f"**{name}** ({tc})\n\n"
                f"现价 **{price:.2f}**，盈利 **{gain_pct:+.1f}%**\n"
                f"已走完目标空间的 **{gain_ratio*100:.0f}%**\n\n"
                f"📌 建议：止损上移至 **{new_stop}**（锁定1/3利润）\n"
                f"目标价仍为 {target:.2f}，继续持有等待"
            )
            alerts.append(('TS2', '📈止损上移锁利润', body, 'YELLOW'))

        # ── 减仓建议（80%空间）──────────────────────────────
        if (gain_ratio >= TRAIL_CFG['reduce_ratio']
                and not st.get('reduce_pushed')):
            self._set(code, 'reduce_pushed', True)
            body = (
                f"## 🎯 建议考虑减仓一半\n"
                f"**{name}** ({tc})\n\n"
                f"现价 **{price:.2f}**，盈利 **{gain_pct:+.1f}%**\n"
                f"已走完目标空间的 **{gain_ratio*100:.0f}%**，接近目标价 {target:.2f}\n\n"
                f"📌 建议：卖出一半仓位落袋为安\n"
                f"剩余仓位继续持有，止损上移至 {round(buy_price + total_space*0.5, 2)}"
            )
            alerts.append(('TS3', '🎯建议减仓一半', body, 'RED'))

        # ── 高位回落预警 ─────────────────────────────────────
        if (peak > buy_price
                and (not st.get('pullback_pushed') or (__import__('time').time() - (st.get('pullback_pushed') if isinstance(st.get('pullback_pushed'), (int, float)) else 0)) > 3600)):
            pullback_pct = (peak - price) / peak * 100
            if pullback_pct >= TRAIL_CFG['pullback_pct']:
                self._set(code, 'pullback_pushed', __import__('time').time())
                peak_gain = (peak - buy_price) / buy_price * 100
                body = (
                    f"## ⚠️ 高位回落预警\n"
                    f"**{name}** ({tc})\n\n"
                    f"持仓期最高价：**{peak:.2f}**（最大盈利 {peak_gain:+.1f}%）\n"
                    f"当前价：**{price:.2f}**，从高点回落 **{pullback_pct:.1f}%**\n\n"
                    f"📌 建议：评估是否止盈离场，避免利润大幅回吐\n"
                    f"当前止损位：{stop_loss:.2f}"
                )
                alerts.append(('TS4', f'⚠️高位回落{pullback_pct:.1f}%', body, 'RED'))
                # 回落推送后重置，下次新高再触发
                # self._set(code, 'pullback_pushed', False)  # FIX: 注释掉，改用冷却机制
                self._set(code, 'peak_price', price)

        return alerts

    def on_new_position(self, code: str):
        """每次检测到新持仓（首次见到）时调用"""
        st = self._get(code)
        if not st or st.get('date', '') != _today():
            self.reset_position(code)

    def on_close_position(self, code: str):
        """平仓时清理状态"""
        if code in self._state:
            del self._state[code]
            self._save()


# ══════════════════════════════════════════════════════════════
# 改进二：盘前竞价预判
# ══════════════════════════════════════════════════════════════

class PreMarketEngine:
    """
    在 09:15~09:25 期间，读取竞价快照，
    于 09:24 推送开盘预判。

    竞价阶段 snapshot 返回的数据和盘中一样，
    只是 volume/amount 反映的是竞价成交量，
    price 反映的是竞价撮合价。
    """

    STATE_FILE = os.path.join(TRACK_PATH, 'premarket_state.json')

    def __init__(self, push_fn, urgent_push_fn, fetch_snapshots_fn, fetch_fundflow_fn):
        """
        push_fn:            push_wechat(title, body)
        urgent_push_fn:     urgent_push_wechat(title, body)
        fetch_snapshots_fn: fetch_snapshots(codes) → list of snap dicts
        fetch_fundflow_fn:  fetch_fund_flow_batch(codes) → dict
        """
        self._push        = push_fn
        self._urgent      = urgent_push_fn
        self._fetch_snap  = fetch_snapshots_fn
        self._fetch_flow  = fetch_fundflow_fn
        self._state       = _safe_read(self.STATE_FILE, {}) or {}

    def _pushed_today(self) -> bool:
        return self._state.get('pushed_date') == _today()

    def _mark_pushed(self):
        self._state['pushed_date'] = _today()
        _safe_write(self.STATE_FILE, self._state)

    def is_auction_time(self) -> bool:
        """是否在竞价时段 09:15~09:25"""
        now = _now()
        start = now.replace(hour=PRE_CFG['auction_start_hour'],
                            minute=PRE_CFG['auction_start_minute'], second=0)
        end   = now.replace(hour=PRE_CFG['auction_end_hour'],
                            minute=PRE_CFG['auction_end_minute'], second=0)
        return start <= now <= end

    def should_push_now(self) -> bool:
        """是否到了推送时间（09:24，每天只推一次）"""
        if self._pushed_today():
            return False
        now = _now()
        return (now.hour == PRE_CFG['push_hour']
                and now.minute >= PRE_CFG['push_minute'])

    def run(self, positions: list, watch_list: list, regime: dict):
        """
        主入口，在主循环的竞价时段调用。
        positions: load_positions()['positions']
        watch_list: load_positions()['watch_list']
        regime: safe_read(regime_today.json)
        """
        if not self.should_push_now():
            return
        if not positions and not watch_list:
            return

        all_codes = []
        code_map  = {}
        for p in positions:
            c = p['ts_code'][:6]
            all_codes.append(c)
            code_map[c] = p
        for w in watch_list:
            c = w.get('ts_code', '')[:6]
            if c and c not in code_map:
                all_codes.append(c)
                code_map[c] = w

        if not all_codes:
            return

        try:
            snaps = self._fetch_snap(all_codes)
            flows = self._fetch_flow(all_codes)
        except Exception:
            return

        if not snaps:
            return

        regime_type  = regime.get('regime_type', 'NEUTRAL') if regime else 'NEUTRAL'
        regime_score = regime.get('regime_score', 50) if regime else 50
        env_desc     = regime.get('adaptive_params', {}).get('env_desc_prefix', '') if regime else ''
        sector_hot   = regime.get('dimension_details', {}).get('sector_rotation', '') if regime else ''

        lines = [
            f"## 🌅 盘前竞价预判 {_now().strftime('%H:%M')}",
            f"",
            f"**市场环境**: {env_desc} {regime_type} (评分{regime_score})",
            f"**热点板块**: {sector_hot}" if sector_hot else "",
            f"",
            f"---",
            f"### 📊 各股竞价分析",
            f"",
        ]

        urgent_flags = []

        for snap in snaps:
            raw_c = snap.get('code', '')
            c = raw_c[2:] if raw_c.startswith(('sh', 'sz')) else raw_c
            if c not in code_map:
                continue

            info       = code_map[c]
            name       = snap.get('name', info.get('name', c))
            price      = float(snap.get('price', 0) or 0)
            pre_close  = float(snap.get('pre_close', 0) or 0)
            volume     = float(snap.get('volume', 0) or 0)
            buy_vol    = float(snap.get('buy_vol', 0) or 0)
            sell_vol   = float(snap.get('sell_vol', 0) or 0)
            limit_up   = float(snap.get('limit_up', 0) or 0)
            limit_down = float(snap.get('limit_down', 0) or 0)

            pct = (price - pre_close) / pre_close * 100 if pre_close > 0 else 0
            total_vol = buy_vol + sell_vol
            buy_pct   = buy_vol / total_vol * 100 if total_vol > 0 else 50.0

            ff = flows.get(c, {}) or {}
            main_net = float(ff.get('main_net', 0) or 0)

            # ── 判断竞价强弱 ──────────────────────────────
            signals = []

            # 方向判断
            if pct >= 3.0:
                signals.append(f"🔥高开{pct:+.1f}%")
            elif pct >= 1.0:
                signals.append(f"🟢高开{pct:+.1f}%")
            elif pct <= -3.0:
                signals.append(f"🔴低开{pct:+.1f}%")
                urgent_flags.append(name)
            elif pct <= -1.0:
                signals.append(f"🟡低开{pct:+.1f}%")
            else:
                signals.append(f"➖平开{pct:+.1f}%")

            # 委买卖比
            if buy_pct >= PRE_CFG['buy_strong_pct']:
                signals.append(f"买盘主导({buy_pct:.0f}%)")
            elif buy_pct <= (100 - PRE_CFG['sell_strong_pct']):
                signals.append(f"卖盘主导({100-buy_pct:.0f}%)")

            # 竞价量能
            if volume > 0:
                signals.append(f"竞价量{volume/10000:.1f}万手")

            # 涨跌停临近
            if price > 0 and limit_up > 0:
                to_limit_up   = (limit_up - price) / price * 100
                to_limit_down = (price - limit_down) / price * 100
                if to_limit_up <= 2.0:
                    signals.append(f"⚡距涨停仅{to_limit_up:.1f}%")
                if to_limit_down <= 2.0:
                    signals.append(f"🚨距跌停仅{to_limit_down:.1f}%")
                    urgent_flags.append(name)

            # 持仓盈亏预判
            is_pos = 'buy_price' in info
            pos_tag = ''
            if is_pos:
                buy_price = float(info.get('buy_price', 0) or 0)
                stop_loss = float(info.get('stop_loss', 0) or 0)
                target    = float(info.get('target', 0) or 0)
                if buy_price > 0:
                    expected_pnl = (price - buy_price) / buy_price * 100
                    pos_tag = f"持仓预期盈亏: **{expected_pnl:+.1f}%**"
                    if price <= stop_loss * 1.01:
                        pos_tag += " ⚠️接近止损"
                        urgent_flags.append(name)

            lines.append(f"**{name}** ({c})")
            lines.append(f"  竞价价 {price:.2f} | {' | '.join(signals)}")
            if pos_tag:
                lines.append(f"  {pos_tag}")
            if main_net != 0:
                lines.append(f"  主力竞价: {_fmt_amount(main_net)}")
            lines.append("")

        # ── 今日操作建议（基于regime）─────────────────────
        lines.append("---")
        lines.append("### 💡 今日操作建议")
        lines.append("")
        advice = _get_regime_advice(regime_type, regime_score)
        lines += advice

        body  = '\n'.join(l for l in lines if l is not None)
        title = f"🌅盘前预判 {env_desc} | {'⚠️关注'+','.join(urgent_flags[:2]) if urgent_flags else '正常开盘'}"

        if urgent_flags:
            self._urgent(title, body)
        else:
            self._push(title, body)

        self._mark_pushed()


def _get_regime_advice(regime_type: str, score: int) -> list:
    """根据市场体制返回今日操作建议"""
    advice_map = {
        'BULL_STRONG': [
            "🟢 **强势多头市场**，趋势明确",
            "· 持仓股可以适当放宽止损，给股价充分运行空间",
            "· 高开强势股可考虑追加，顺势而为",
            "· 重点关注放量突破的强势股",
        ],
        'BULL_WEAK': [
            "🟡 **偏多但力度不强**，注意节奏",
            "· 维持现有持仓，不轻易加仓",
            "· 止损纪律要严格，弱势股及时清仓",
            "· 关注资金是否从持仓股撤出",
        ],
        'NEUTRAL': [
            "⚪ **市场中性**，方向不明",
            "· 降低仓位期望，做好快进快出准备",
            "· 持仓止损适当收紧（比正常缩短10-15%距离）",
            "· 不追高，有利润的股票考虑减仓",
        ],
        'RANGE': [
            "🔄 **震荡市**，高抛低吸为主",
            "· 趋势策略失效，避免追涨杀跌",
            "· 止损收紧，盈利及时落袋",
            "· 持仓超过3日未盈利的考虑清仓",
        ],
        'BEAR': [
            "🔴 **弱势下跌市**，保护资金为先",
            "· **建议降低仓位至30%以下**",
            "· 所有持仓止损上移，一旦触发坚决执行",
            "· 不做左侧抄底，等待市场企稳信号",
        ],
        'PANIC': [
            "🚨 **恐慌市**，现金为王",
            "· **强烈建议清仓观望**",
            "· 不计成本止损，保住本金",
            "· 等待regime评分回升到50+再重新入场",
        ],
    }
    return advice_map.get(regime_type, [
        "⚪ 环境信号不明确，保持谨慎",
        "· 维持现有止损，不轻易加仓",
    ])


# ══════════════════════════════════════════════════════════════
# 改进三：市场环境滤网
# ══════════════════════════════════════════════════════════════

class RegimeFilter:
    """
    每轮轮询开始时调用 get_params()，
    根据当前 regime 返回动态参数。

    核心作用：
      · 在熊市/恐慌市环境下，自动收紧各项告警阈值
      · 在熊市/恐慌市下，主动推送"不适合持仓"警告
      · 让同一套代码在不同市场环境下有完全不同的行为
    """

    WARN_FILE = os.path.join(TRACK_PATH, 'regime_warn_state.json')

    def __init__(self, push_fn, urgent_push_fn):
        self._push   = push_fn
        self._urgent = urgent_push_fn
        self._state  = _safe_read(self.WARN_FILE, {}) or {}

    def _save(self):
        _safe_write(self.WARN_FILE, self._state)

    def load_regime(self) -> dict:
        """读取今日 regime，返回 {} 如果不存在"""
        regime_file = os.path.join(TRACK_PATH, 'regime_today.json')
        data = _safe_read(regime_file, {})
        if not data:
            return {}
        # 检查是否是今日的（允许昨日8:30的数据，因为regime每日只更新一次）
        detect_date = data.get('detect_date', '')
        today = _today()
        yesterday = (datetime.datetime.now() - datetime.timedelta(days=1)).strftime('%Y%m%d')
        if detect_date not in (today, yesterday):
            return {}
        return data

    def get_params(self, regime: dict) -> dict:
        """
        返回当前环境下的动态参数，供主循环使用。
        {
          'stop_mult':      float,  止损阈值乘数
          'fund_mult':      float,  资金流阈值乘数
          'warn_holding':   bool,   是否推送持仓不适警告
          'emergency':      bool,   是否进入紧急模式
          'regime_type':    str,
          'regime_score':   int,
          'env_desc':       str,
        }
        """
        if not regime:
            return self._default_params()

        rtype = regime.get('regime_type', 'NEUTRAL')
        cfg   = REGIME_CFG.get(rtype, REGIME_CFG['NEUTRAL'])

        return {
            'stop_mult':    cfg.get('stop_mult', 1.0),
            'fund_mult':    cfg.get('fund_mult', 1.0),
            'warn_holding': cfg.get('warn_holding', False),
            'emergency':    cfg.get('emergency', False),
            'regime_type':  rtype,
            'regime_score': regime.get('regime_score', 50),
            'env_desc':     regime.get('adaptive_params', {}).get('env_desc_prefix', ''),
        }

    def _default_params(self) -> dict:
        return {
            'stop_mult': 1.0, 'fund_mult': 1.0,
            'warn_holding': False, 'emergency': False,
            'regime_type': 'UNKNOWN', 'regime_score': 50, 'env_desc': '',
        }

    def check_and_warn(self, regime: dict, positions: list):
        """
        在熊市/恐慌市下，主动推送持仓风险警告。
        每种 regime 类型每天只推送一次。
        """
        if not regime or not positions:
            return

        rtype = regime.get('regime_type', 'NEUTRAL')
        cfg   = REGIME_CFG.get(rtype, {})

        if not cfg.get('warn_holding'):
            return

        warn_key = f"regime_warn_{_today()}_{rtype}"
        if self._state.get(warn_key):
            return

        score    = regime.get('regime_score', 50)
        env_desc = regime.get('adaptive_params', {}).get('env_desc_prefix', '')
        pos_names = ', '.join(p.get('name', '?') for p in positions[:5])
        details  = regime.get('dimension_details', {})

        if rtype == 'PANIC':
            title = f"🚨市场恐慌 请考虑清仓"
            body  = (
                f"## 🚨 市场进入恐慌状态\n\n"
                f"**体制评分**: {score} | {env_desc}\n\n"
                f"当前持仓：{pos_names}\n\n"
                f"**强烈建议清仓观望**，现金是最好的仓位\n\n"
                f"### 市场信号\n"
            )
            push_fn = self._urgent
        else:  # BEAR
            title = f"⚠️弱势市场 建议降仓"
            body  = (
                f"## ⚠️ 市场进入弱势状态\n\n"
                f"**体制评分**: {score} | {env_desc}\n\n"
                f"当前持仓：{pos_names}\n\n"
                f"**建议将仓位降至30%以下**，收紧所有止损\n\n"
                f"### 市场信号\n"
            )
            push_fn = self._push

        for dim, detail in details.items():
            body += f"· {detail}\n"

        push_fn(title, body)
        self._state[warn_key] = True
        self._save()

    def apply_to_alert(
        self,
        alert_tuple: tuple,
        params: dict,
    ) -> Optional[tuple]:
        """
        根据 regime 参数决定是否放行/升级某个告警。
        返回 None 表示压制该告警，否则返回（可能修改级别的）告警。
        """
        alert_id, title, body, level = alert_tuple
        rtype = params.get('regime_type', 'NEUTRAL')

        # 恐慌市：所有告警都升级为URGENT
        if params.get('emergency'):
            if level in ('YELLOW', 'GREEN'):
                return (alert_id, title, body, 'RED')
            return alert_tuple

        # 熊市：绿色告警压制，黄色升级为红色
        if rtype == 'BEAR':
            if level == 'GREEN':
                return None
            if level == 'YELLOW':
                return (alert_id, title, body, 'RED')
            return alert_tuple

        # 震荡市：绿色告警压制（减少噪音）
        if rtype in ('RANGE', 'NEUTRAL'):
            if level == 'GREEN':
                return None
            return alert_tuple

        return alert_tuple


# ══════════════════════════════════════════════════════════════
# 对外接口：初始化函数（在 SentinelEngine.__init__ 里调用）
# ══════════════════════════════════════════════════════════════

def init_v82_engines(push_fn, urgent_push_fn, fetch_snapshots_fn, fetch_fundflow_fn):
    """
    初始化三个引擎，返回 (trailing, premarket, regime_filter)
    在 SentinelEngine.__init__ 里调用一次。

    示例：
        
        # [HP-5] 盘前情绪报告融合
        self.premarket_report = {}
        premarket_path = os.path.join(self.base_path, 'data', 'sentinel_premarket_report.json')
        if os.path.exists(premarket_path):
            try:
                with open(premarket_path, 'r', encoding='utf-8') as f:
                    self.premarket_report = json.load(f)
            except Exception:
                pass
                
        self.trailing, self.premarket, self.regime_filter = \
            init_v82_engines(push_wechat, urgent_push_wechat,
                             fetch_snapshots, fetch_fund_flow_batch)
    """
    trailing      = TrailingStopEngine()
    premarket     = PreMarketEngine(push_fn, urgent_push_fn,
                                    fetch_snapshots_fn, fetch_fundflow_fn)
    regime_filter = RegimeFilter(push_fn, urgent_push_fn)
    return trailing, premarket, regime_filter


# ── 增强告警模块 ──────────────────────────────────
try:
    from jaeger_sentinel_alerts import (
        AlertHistoryCache, check_enhanced_alerts,
        format_enhanced_alert, is_priority_enough_to_push_now,
    )
    _ENHANCED_ALERTS_LOADED = True
except Exception:
    _ENHANCED_ALERTS_LOADED = False
    class AlertHistoryCache:
        def update(self, *a, **k): pass
        def in_cooldown(self, *a, **k): return False
        def set_cooldown(self, *a, **k): pass
    def check_enhanced_alerts(*a, **k): return []
    def format_enhanced_alert(*a, **k): return ""
    def is_priority_enough_to_push_now(l): return False

"""

# ============================================================
# [加固层] 引入 jaeger_core 统一封装（覆盖硬编码配置）
# ============================================================
try:
    from jaeger_core import (
        BASE_PATH as _BASE_PATH, TRACK_PATH as _TRACK_PATH,
        log as _core_log, log_error,
        safe_json_save, safe_json_load,
        push_wechat as _push_wechat, call_ai_chain as _call_ai_chain,
        safe_tushare_call, relay_get_snapshots,
        get_today_str, normalize_code, get_config
    )
    _CORE_OK = True
    BASE_PATH  = _BASE_PATH
    TRACK_PATH = _TRACK_PATH
except ImportError:
    _CORE_OK = False
    def _push_wechat(t, c, **kw): pass
    def _call_ai_chain(p, **kw): return ""
    def safe_json_save(f, d, **kw):
        import json as _j, os as _o
        _o.makedirs(_o.path.dirname(f) or ".", exist_ok=True)
        with open(f, "w", encoding="utf-8") as fh: _j.dump(d, fh, ensure_ascii=False, indent=2)
        return True
    def safe_json_load(f, d=None):
        try:
            import json as _j
            with open(f, encoding="utf-8") as fh: return _j.load(fh)
        except Exception: return d
    def safe_tushare_call(*a, **kw): return None
    def relay_get_snapshots(codes, **kw): return []
    def get_today_str(): import datetime; return datetime.date.today().strftime('%Y%m%d')
    def normalize_code(c): return c
    def get_config(k, d=None): return d

============================================================
🛡️ Jaeger Sentinel  [加固版 V7.1]
============================================================
加固清单（对比原版 jaeger_sentinel.py）：
  BUG-S1  Relay 断线时整轮崩溃 → 改为失败等待，不退出主循环
  BUG-S2  fund_flow 批量失败时 fund_flows={} 导致 ff=None 传到下游
          然后 ff.get() 抛 AttributeError → 所有访问加 None 守卫
  BUG-S3  positions.json 损坏时 json.load() 抛异常导致进程崩溃
          → 改用 safe_read_json + 备份恢复
  BUG-S4  AI 每次调用都重新 list models，每轮60次 HTTP → 改为缓存
  BUG-S5  parse_tactics_triggers() 正则在某些md格式下无限递归匹配
          → 加超时保护 + try/except 包裹每只股票
  BUG-S6  circ_mv 单位混用（有时万元有时亿元）→ 统一转万元
  BUG-S7  WECHAT_KEY 硬编码但有时从 config.json 读取，两处不一致
          → 统一从 CFG 读取
  BUG-S8  combat.latest_metrics 在删除持仓后仍残留，产生"幽灵推送"
          → 主循环每轮清理不在持仓列表的 key
  BUG-S9  Sentinel 退出时 positions.json 不存在也不报错 → 加判断
  BUG-S10 summary_queue 无限增长，长时间运行后内存溢出 → 限制最大长度
============================================================
"""

import os, sys, json, time, signal, re, datetime, traceback
from collections import defaultdict
import requests

from jaeger_core import CFG
from jaeger_core import (
    log, push_wechat, normalize_code, code6,
    is_trading_time, secs_to_next_session,
    fetch_snapshots, fetch_fund_flow_batch, relay_get_snapshots,
    call_ai_chain, call_ai_chain_fast, call_ai_local_fast,  # V19.0: 本地优先
    safe_read_json, safe_write_json, fmt_amount
)
try:
    from jaeger_core import urgent_push_wechat
except ImportError:
    # 降级：urgent_push 走普通推送
    def urgent_push_wechat(title, content, module=''):
        return push_wechat(title, content, module=module)

POLL_INTERVAL       = CFG.POLL_INTERVAL
SUMMARY_INTERVAL    = CFG.SUMMARY_INTERVAL
MAX_AI_PER_HOUR     = CFG.MAX_AI_PER_HOUR
PRICE_CACHE_LEN     = 30
MAX_SUMMARY_QUEUE   = 50   # BUG-S10: 限制队列长度

COOLDOWN_CONFIG = {
    'R1': 300, 'R7': 300, 'F1': 900, 'F2': 900,
    'TR1': 300, 'TR2': 900, 'TR3': 300, 'TR4': 300, 'TR5': 300, 'TR6': 1800,
    'F3': 1800, 'R3': 600, 'R4': 600, 'R5': 600, 'R6': 600,
    'R8': 600, 'R9': 600, 'R9_up': 600,
    'R2': 0, 'W1': 0, 'W2': 0, 'COMBAT': 600,
    'BIG_IN': 1800,   # 大资金涌入冷却30分钟
    'BIG_OUT': 1800,  # 大资金出逃冷却30分钟
}

FUND_CONFIRM_NET_PCT = 3.0
FUND_ALERT_MV_PCT    = 0.5

# 6-FIX: 大资金即时推送阈值（超过以下任一条件立即推送，不等待 AI 分析）
BIG_FUND_ABS_WAN    = 8000   # 净流入/出绝对值超过8000万触发实时推送
BIG_FUND_MV_PCT     = 3.0    # 净流入/出占流通市值比超过3%触发实时推送
FUND_REVERSAL_MIN    = 500
FUND_SPEED_RATIO     = 2.0


# ══════════════════════════════════════════════
# 持仓管理
# ══════════════════════════════════════════════
def load_positions() -> dict:
    """BUG-S3：safe_read_json 自动处理损坏和备份恢复
    V11.3: 监控池 = 持仓 + AI Focus Top10（不再读原 watch_list）
    """
    data = safe_read_json(CFG.POSITIONS_FILE, default={'positions': [], 'watch_list': []})
    if 'positions' not in data:
        data['positions'] = []
    # V11.3: 用 ai_focus Top10 替代原 watch_list 作为盘中监控池
    focus_stocks = load_ai_focus()
    focus_wl = []
    existing = set(p.get('ts_code', '') for p in data.get('positions', []))
    for fs in focus_stocks:
        tc = fs.get('ts_code', '')
        if tc and tc not in existing:
            focus_wl.append({
                'ts_code': tc,
                'name':    fs.get('name', ''),
                'reason':  f"AI-Focus#{fs.get('rank',0)} score:{fs.get('score',0)}",
                'source':  'ai_focus',
            })
            existing.add(tc)
    data['watch_list'] = focus_wl
    return data


def save_positions(data: dict):
    safe_write_json(CFG.POSITIONS_FILE, data)


def _sync_yoga_state_positions(positions: list):
    """V17.4: 将 positions.json 的持仓同步到 yoga_state.json
    使 live_sentry 自动联动（≤60s内生效）
    """
    state_file = os.path.join(CFG.BASE_PATH, 'track', 'yoga_state.json')
    try:
        state = safe_read_json(state_file, default={})
        state['positions'] = positions
        state['updated_at'] = datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S')
        safe_write_json(state_file, state)
        log(f"🔗 yoga_state.json 持仓已同步: {len(positions)}只")
    except Exception as e:
        log(f"⚠️ yoga_state 同步失败: {e}", 'WARN')

def load_ai_focus() -> list:
    """加载 AI 筛选 Top10 重点关注标的"""
    focus_file = os.path.join(CFG.BASE_PATH, "track", "ai_focus.json")
    try:
        data = safe_read_json(focus_file, default={})
        stocks = data.get("stocks", [])
        if stocks:
            log(f"🎯 AI Focus 已加载: {len(stocks)} 只重点关注标的")
        return stocks
    except Exception:
        return []


# ══════════════════════════════════════════════
# 自动联动 Confirm 模块
# ══════════════════════════════════════════════
def auto_link_confirm() -> int:
    """
    D4-FIX: 读取新版 confirm_result.entered（加固版 Confirm 写法）。
    D5-FIX: 第二路径兼容 decision.picks（action==BUY），
            同时不依赖旧版 confirm.data 字段。

    读取优先级：
      1. confirm_result.entered   ← 加固版 Confirm 写入
      2. decision.picks[action=BUY] ← Confirm/Pipeline 均写此格式
      3. 旧版 confirm.data         ← V6.1 及以前兼容
    """
    today = datetime.datetime.now().strftime('%Y%m%d')
    pick_file = os.path.join(CFG.TRACK_PATH, f'pick_{today}.json')
    if not os.path.exists(pick_file):
        return 0
    record = safe_read_json(pick_file, default={})
    if not record:
        return 0

    candidates = []

    # ── 优先级1：confirm_result.entered（加固版 Confirm V6.2-H 格式）──
    entered = record.get('confirm_result', {}).get('entered', [])
    for e in entered:
        tc = e.get('ts_code') or ''
        if not tc and e.get('code'):
            # confirm 只写了 6 位 code，补全后缀
            c6 = e['code']
            tc = (c6 + '.SZ' if c6[:1] in ('0','3') else c6 + '.SH')
        if not tc:
            continue
        candidates.append({
            'ts_code':     tc,
            'name':        e.get('name', ''),
            'entry_price': e.get('entry_price', 0),
            'stop_loss':   e.get('stop_loss', 0),
            'target':      e.get('target', 0),
        })

    # ── 优先级2：decision.picks（action==BUY）──
    if not candidates:
        for p in record.get('decision', {}).get('picks', []):
            if p.get('action') == 'BUY' and p.get('ts_code'):
                candidates.append({
                    'ts_code':     p.get('ts_code', ''),
                    'name':        p.get('name', ''),
                    'entry_price': p.get('entry_price', 0),
                    'stop_loss':   p.get('stop_loss', 0),
                    'target':      p.get('target', 0),
                })

    # ── 优先级3：旧版 confirm.data（V6.1 兼容）──
    if not candidates:
        picks     = record.get('decision', {}).get('picks', [])
        pick_map  = {p.get('ts_code', ''): p for p in picks}
        for c in record.get('confirm', {}).get('data', []):
            if '确认' in c.get('signal', '') or '企稳' in c.get('signal', ''):
                tc = c.get('ts_code', '')
                pk = pick_map.get(tc, {})
                candidates.append({
                    'ts_code':     tc,
                    'name':        c.get('name', ''),
                    'entry_price': pk.get('entry_price', c.get('open', 0)),
                    'stop_loss':   pk.get('stop_loss', 0),
                    'target':      pk.get('target', 0),
                })

    if not candidates:
        return 0

    # ⚠️ V11.2: 不再自动写入持仓，只推送建议，由用户决定是否买入
    notified = 0
    for cand in candidates:
        tc = cand.get("ts_code", "")
        if not tc:
            continue
        bp = _parse_price(cand.get("entry_price", 0))
        sl = _parse_price(cand.get("stop_loss", 0)) or round(bp * 0.97, 2)
        tg = _parse_price(cand.get("target", 0)) or round(bp * 1.05, 2)
        log(f"📋 确认建议(不自动建仓): {cand.get('name','')} ({tc}) 入场:{bp} 止损:{sl} 目标:{tg}")
        notified += 1
    return notified


def _parse_price(val) -> float:
    """安全解析价格字段（可能是字符串区间如 '12.5-12.8'）"""
    try:
        s = str(val).replace('元', '').strip()
        if '-' in s and s[0] != '-':
            return float(s.split('-')[0].strip())
        return float(s)
    except:
        return 0.0


# ══════════════════════════════════════════════
# 哨兵引擎（加固版）
# ══════════════════════════════════════════════


# ══════════════════════════════════════════════════════════════
# 盘中指数动态跟踪器 — 每轮心跳刷新三大指数实时涨跌
# ══════════════════════════════════════════════════════════════
INDEX_CODES  = ["sh000001", "399001", "399006"]       # 上证/深成/创业板
INDEX_NAMES  = {"000001": "上证", "399001": "深成", "399006": "创业板"}
INDEX_WEIGHT = {"000001": 0.45,  "399001": 0.30,  "399006": 0.25}

INTRADAY_THRESHOLDS = [
    ( 1.0,  85, "🟢强势"),
    ( 0.3,  70, "🟡偏多"),
    (-0.3,  55, "⚪中性"),
    (-0.8,  35, "🟠偏弱"),
    (-1.5,  20, "🔴弱势"),
    (-99,   10, "🚨极弱"),
]

REGIME_THRESHOLD_MAP = {
    80: "BULL_STRONG", 60: "BULL_WEAK", 40: "OSCILLATION",
    25: "BEAR_WEAK",   10: "BEAR_STRONG", 0: "PANIC",
}


class IntraDayIndexTracker:
    """Intraday index tracker - refresh major index data each tick"""

    REGIME_FILE  = os.path.join(CFG.BASE_PATH, "regime_today.json")
    FUSION_RATIO = 0.40   # intraday 占比40%，静态 regime 占60%

    def __init__(self, push_fn):
        self._push       = push_fn
        self._last_regime = None       # 上次 live_regime（防抖：同级不重复推送）
        self._tick_count  = 0
        self._index_pcts  = {}         # {code6: pct_chg}
        self._intraday_score = 50
        self._live_score     = 50
        self._live_regime    = "OSCILLATION"
        self._live_desc      = ""
        log("📊 IntraDayIndexTracker 已初始化")

    def tick(self) -> dict:
        """Tick once per loop. Returns {live_score, live_regime, live_desc, index_pcts}"""
        self._tick_count += 1
        try:
            snaps = relay_get_snapshots(INDEX_CODES)
            if not snaps:
                return self._result()

            # 计算各指数涨跌幅
            weighted_pct = 0.0
            pcts = {}
            for snap in snaps:
                raw_c = snap.get("code", "")
                c6 = raw_c[2:] if raw_c.startswith(("sh", "sz")) else raw_c
                price = float(snap.get("price", 0) or 0)
                pre   = float(snap.get("pre_close", 0) or 0)
                if price <= 0 or pre <= 0:
                    continue
                pct = (price - pre) / pre * 100
                pcts[c6] = round(pct, 2)
                w = INDEX_WEIGHT.get(c6, 0)
                weighted_pct += pct * w

            self._index_pcts = pcts

            # 加权涨跌 → intraday_score
            for thresh, score, desc in INTRADAY_THRESHOLDS:
                if weighted_pct >= thresh:
                    self._intraday_score = score
                    self._live_desc      = desc
                    break

            # 读取静态 regime_score
            static_score = 50
            try:
                regime_data = _safe_read(self.REGIME_FILE, {})
                static_score = int(regime_data.get("regime_score", 50))
            except Exception:
                pass

            # 融合
            self._live_score = int(
                self.FUSION_RATIO * self._intraday_score +
                (1 - self.FUSION_RATIO) * static_score
            )

            # 分类
            old_regime = self._live_regime
            for threshold in sorted(REGIME_THRESHOLD_MAP.keys(), reverse=True):
                if self._live_score >= threshold:
                    self._live_regime = REGIME_THRESHOLD_MAP[threshold]
                    break

            # 体制变化时推送警告（降级时推送，升级也推送，但同级不重复）
            if self._last_regime is not None and self._live_regime != old_regime:
                old_rank = self._regime_rank(old_regime)
                new_rank = self._regime_rank(self._live_regime)
                pct_text = " | ".join(
                    f"{INDEX_NAMES.get(k,k)}{v:+.2f}%"
                    for k, v in sorted(pcts.items())
                )
                if new_rank < old_rank:
                    title = f"🔻大盘恶化 {old_regime}→{self._live_regime}"
                    body  = (
                        f"## 🔻 盘中大盘环境恶化\n\n"
                        f"**评级变化**: {old_regime} → **{self._live_regime}**\n"
                        f"**融合评分**: {self._live_score}（盘中{self._intraday_score} + 日级{static_score}）\n\n"
                        f"### 📊 当前指数\n{pct_text}\n\n"
                        f"⚠️ 建议收紧止损、降低仓位"
                    )
                    try:
                        urgent_push_wechat(title, body)
                    except Exception:
                        self._push(title, body)
                else:
                    title = f"🔺大盘好转 {old_regime}→{self._live_regime}"
                    body  = (
                        f"## 🔺 盘中大盘环境好转\n\n"
                        f"**评级变化**: {old_regime} → **{self._live_regime}**\n"
                        f"**融合评分**: {self._live_score}\n\n"
                        f"### 📊 当前指数\n{pct_text}\n"
                    )
                    self._push(title, body)

            self._last_regime = self._live_regime

            # 写入 regime_today.json 的 intraday_live 字段
            if self._tick_count % 5 == 0:
                self._persist(pcts, static_score)

            # 日志（每5轮打一次）
            if self._tick_count % 5 == 0:
                pct_text = " | ".join(
                    f"{INDEX_NAMES.get(k,k)}{v:+.2f}%"
                    for k, v in sorted(pcts.items())
                )
                log(f"📊 指数跟踪 | {pct_text} | 盘中{self._intraday_score} 融合{self._live_score} [{self._live_regime}]")

        except Exception as e:
            if self._tick_count % 10 == 0:
                log(f"⚠️ IndexTracker: {e}", "WARN")

        return self._result()

    def _persist(self, pcts: dict, static_score: int):
        """Persist intraday live data to regime_today.json"""
        try:
            data = _safe_read(self.REGIME_FILE, {})
            if not data:
                return
            data["intraday_live"] = {
                "update_time":     _now().strftime("%H:%M:%S"),
                "index_pcts":      pcts,
                "intraday_score":  self._intraday_score,
                "live_score":      self._live_score,
                "live_regime":     self._live_regime,
                "live_desc":       self._live_desc,
                "static_regime":   data.get("regime_type", "OSCILLATION"),
                "static_score":    static_score,
            }
            _safe_write(self.REGIME_FILE, data)
        except Exception:
            pass

        # ── FIX-ENV: 同步刷新 env_today.json，让 Monitor 读到实时数据 ──
        try:
            env_path = os.path.join(CFG.BASE_PATH, "output", "env_today.json")
            pct_text = " | ".join(
                f"{INDEX_NAMES.get(k,k)}{v:+.2f}%"
                for k, v in sorted(pcts.items())
            )
            env_desc = f"{self._live_regime}({pct_text})"
            env_data = {
                "trade_date":  _now().strftime("%Y%m%d"),
                "env_score":   self._live_score,
                "env_desc":    env_desc,
                "zt_count":    0,
                "hot_sectors": [],
                "source":      "IntraDayIndexTracker",
                "update_time": _now().strftime("%H:%M:%S"),
            }
            # 保留 Scanner 写入的 zt_count 和 hot_sectors
            try:
                old = _safe_read(env_path, {})
                if old.get("zt_count"):
                    env_data["zt_count"] = old["zt_count"]
                if old.get("hot_sectors"):
                    env_data["hot_sectors"] = old["hot_sectors"]
            except Exception:
                pass
            _safe_write(env_path, env_data)
        except Exception:
            pass

    def _result(self) -> dict:
        return {
            "live_score":   self._live_score,
            "live_regime":  self._live_regime,
            "live_desc":    self._live_desc,
            "index_pcts":   dict(self._index_pcts),
            "intraday_score": self._intraday_score,
        }

    @staticmethod
    def _regime_rank(regime: str) -> int:
        """Regime rank: higher number means stronger"""
        rank = {"BULL_STRONG": 6, "BULL_WEAK": 5, "OSCILLATION": 4,
                "BEAR_WEAK": 3, "BEAR_STRONG": 2, "PANIC": 1}
        return rank.get(regime, 0)


class SentinelEngine:
    def __init__(self):
        self.price_cache    = defaultdict(list)
        self.cooldown_map   = {}
        self.ai_call_count  = 0
        self.ai_call_hour   = -1
        self.running        = True
        self.cycle_count    = 0
        self.fund_flow_cache = {}
        self.summary_queue  = []   # BUG-S10 限制最大长度
        self.last_summary   = None
        self.push_count     = 0

        # ── 增强告警历史缓存 ────────────────────────────
        self.alert_hist = AlertHistoryCache()

        # ── V8.2 引擎初始化 ──────────────────────────────────
        if _V82_LOADED:
            self.trailing, self.premarket, self.regime_filter = init_v82_engines(
                push_wechat, urgent_push_wechat,
                fetch_snapshots, fetch_fund_flow_batch,
            )
        else:
            self.trailing, self.premarket, self.regime_filter = init_v82_engines()
        self._regime_params = {}   # 当前轮次 regime 参数缓存
        self._known_positions = set()  # 用于检测新建仓
        self._tactics       = {}
        self._last_mtime    = 0

        # 可选模块（加固：import 失败不崩溃）
        self.combat = None
        self._combat_baseline_loaded = False   # FIX-C1: 基线加载标记

        # WatchlistSentry 初始化
                # 盘中指数动态跟踪器
        self.index_tracker = IntraDayIndexTracker(push_wechat)

        self.sentry = WatchlistSentry(
            relay_url='http://127.0.0.1:5088',
            push_func=push_wechat,
            base_path='/Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base',
        )

        # NewsRadar 初始化
        self.radar = None
        if _RADAR_LOADED:
            try:
                self.radar = NewsRadar(
                    push_func=push_wechat,
                    urgent_push_func=urgent_push_wechat,
                    base_path='/Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base',
                )
                log("📡 NewsRadar 消息雷达已加载")
            except Exception as _nre:
                log(f"NewsRadar 初始化失败 (可选): {_nre}", 'WARN')
        try:
            from yoga_combat import CombatEngine
            self.combat = CombatEngine(
                CFG.RELAY_URL, CFG.RELAY_SECRET,
                base_path=CFG.BASE_PATH,
                tushare_token=CFG.TUSHARE_TOKEN,
            )
            log("⚔️ Combat 四维盘口引擎已加载")
        except Exception as e:
            log(f"Combat 未加载 (可选): {e}", 'WARN')

    # ── 冷却管理 ──
    def _in_cooldown(self, ts_code: str, rule: str) -> bool:
        key = (ts_code, rule)
        if key in self.cooldown_map:
            if (datetime.datetime.now() - self.cooldown_map[key]).total_seconds() < COOLDOWN_CONFIG.get(rule, 600):
                return True
        return False

    def _set_cooldown(self, ts_code: str, rule: str):
        self.cooldown_map[(ts_code, rule)] = datetime.datetime.now()

    # ── 缓存更新 ──
    def _update_cache(self, ts_code: str, snap: dict, ff: dict):
        entry = {
            'time': datetime.datetime.now().strftime('%H:%M:%S'),
            'price':     float(snap.get('price', 0)),
            'pre_close': float(snap.get('pre_close', 0)),
            'high':      float(snap.get('high', 0)),
            'low':       float(snap.get('low', 0)),
            'volume':    float(snap.get('volume', 0)),
            'amount':    float(snap.get('amount', 0)),
            'turnover':  float(snap.get('turnover_rate', 0)),
            # BUG-S2: ff 可能是 None
            'main_net':  float(ff['main_net']) if ff and 'main_net' in ff else 0,
            'main_pct':  float(ff['main_pct']) if ff and 'main_pct' in ff else 0,
        }
        cache = self.price_cache[ts_code]
        cache.append(entry)
        if len(cache) > PRICE_CACHE_LEN:
            self.price_cache[ts_code] = cache[-PRICE_CACHE_LEN:]

    # ── AI 调用（BUG-S4: 频率控制 + 统一入口）──
    def _ai_judge(self, position: dict, snap: dict, alerts: list, ff: dict) -> str:
        now_hour = datetime.datetime.now().hour
        if now_hour != self.ai_call_hour:
            self.ai_call_count = 0
            self.ai_call_hour  = now_hour
        if self.ai_call_count >= MAX_AI_PER_HOUR:
            return ''
        self.ai_call_count += 1

        tc     = position.get('ts_code', '')
        name   = position.get('name', tc)
        price  = float(snap.get('price', 0))
        pre    = float(snap.get('pre_close', 0))
        pct    = (price - pre) / pre * 100 if pre > 0 else 0
        # F3-FIX: 区分紧急/普通告警，资金方向明确，指令选项清晰
        urgent_alerts = [a for a in alerts if a[3] == 'URGENT']
        normal_alerts = [a for a in alerts if a[3] != 'URGENT']
        alert_lines   = []
        for a in urgent_alerts:
            alert_lines.append(f"  🚨【紧急】{a[1]}: {a[2]}")
        for a in normal_alerts:
            emo = '🟡' if a[3] == 'YELLOW' else ('🟢' if a[3] == 'GREEN' else '🔴')
            alert_lines.append(f"  {emo}{a[1]}: {a[2]}")
        alert_text = '\n'.join(alert_lines) if alert_lines else '  无'

        # BUG-S2: ff 可能是 None
        fund_text = ''
        if ff:
            mn = ff.get('main_net', 0)
            mp = ff.get('main_pct', 0)
            fund_text = f"\n资金：主力{'净流入' if mn >= 0 else '净流出'}{abs(mn):.0f}万(净比{mp:+.1f}%)"

        # FIX-C3: 从 combat.latest_metrics 取四维指标，注入 AI prompt
        combat_text = ''
        if self.combat:
            try:
                m = self.combat.latest_metrics.get(tc.split('.')[0], {})
                if m:
                    sigs = '/'.join(m.get('signals', [])) or '无'
                    moat_s = m.get('moat_status', 'INACTIVE')
                    combat_text = (
                        f"\n【战斗指标】"
                        f"LDS:{m.get('lds',0):.0f}(多空驱动) | "
                        f"RVOL:{m.get('rvol',0):.2f}x(量能) | "
                        f"OBI:{m.get('obi_smooth',0):+.2f}(订单失衡) | "
                        f"VWAP:{'上方✅' if m.get('vwap_pos') else '下方⚠️'} | "
                        f"战斗分:{m.get('combat_score',0)}/100"
                        f"\n信号:{sigs}"
                        + (f" | 护城河:{moat_s}" if moat_s != 'INACTIVE' else '')
                    )
            except Exception:
                pass

        # FIX-ENV-AI: 注入实时大盘环境到 AI prompt
        env_text = ""
        try:
            trk = self.index_tracker
            if trk and trk._index_pcts:
                idx_parts = " | ".join(
                    f"{INDEX_NAMES.get(k,k)}{v:+.2f}%"
                    for k, v in sorted(trk._index_pcts.items())
                )
                env_text = (
                    f"\n【大盘环境】{idx_parts} | "
                    f"评分:{trk._live_score}/100 | "
                    f"评级:{trk._live_regime}"
                )
        except Exception:
            pass

        prompt = (
            f"【持仓监控】你是短线操盘手，正在监控持仓股 {name}({tc})。\n"
            f"买入价:{position.get('buy_price','?')} | 止损:{position.get('stop_loss','?')} | 目标:{position.get('target','?')}\n"
            f"{env_text}"
            f"\n【异动信号】\n{alert_text}"
            f"\n【实时行情】现价:{price:.2f}元 | 涨跌:{pct:+.2f}%{fund_text}"
            f"{combat_text}"
            f"\n\n基于大盘环境和个股异动，请直接给出操作指令（选一个，后跟2句理由）：\n"
            f"✅继续持仓 / ⚠️警惕观察 / 🔻部分减仓 / ❌立即清仓"
        )
        return call_ai_local_fast(prompt, timeout=15, label=f'Sentinel-{name}')  # V19.0: 本地优先，盘中0延迟

    # ── 价格规则异动检测 ──
    def _check_price_alerts(self, position: dict, snap: dict) -> list:
        alerts = []
        tc     = position['ts_code']
        price  = float(snap.get('price', 0))
        pre    = float(snap.get('pre_close', 0))
        if price <= 0 or pre <= 0:
            return alerts

        pct    = (price - pre) / pre * 100
        cache  = self.price_cache.get(tc, [])

        # R1: 触及止损
        sl = float(position.get('stop_loss', 0))
        if sl > 0 and price <= sl:
            bp = float(position.get('buy_price', 0))
            highest = max((c['price'] for c in cache), default=price)
            if not (bp > 0 and highest < bp * 0.99):
                if not self._in_cooldown(tc, 'R1'):
                    alerts.append(('R1', '🚨触及止损', f'现价{price:.2f}≤止损{sl:.2f}', 'URGENT', 'REDLINE'))
                    self._set_cooldown(tc, 'R1')

        # R2: 触及目标
        tg = float(position.get('target', 0))
        if tg > 0 and price >= tg:
            if not self._in_cooldown(tc, 'R2'):
                alerts.append(('R2', '🎯触及目标', f'现价{price:.2f}≥目标{tg:.2f}', 'GREEN', 'INFO'))
                self._set_cooldown(tc, 'R2')

        # R3/R4: 5分钟急涨/急跌
        if len(cache) >= 5:
            p5 = cache[-5]['price']
            if p5 > 0:
                chg5 = (price - p5) / p5 * 100
                if chg5 >= 3.0 and not self._in_cooldown(tc, 'R3'):
                    alerts.append(('R3', '📈急涨', f'5min+{chg5:.1f}%', 'YELLOW', 'OBSERVE'))
                    self._set_cooldown(tc, 'R3')
                elif chg5 <= -3.0 and not self._in_cooldown(tc, 'R4'):
                    alerts.append(('R4', '📉急跌', f'5min{chg5:.1f}%', 'RED', 'OBSERVE'))
                    self._set_cooldown(tc, 'R4')

        # R6: 冲板 / R7: 逼近跌停
        if pct >= 8.0 and not self._in_cooldown(tc, 'R6'):
            alerts.append(('R6', '⬆️冲板', f'涨{pct:.1f}%', 'GREEN', 'OBSERVE'))
            self._set_cooldown(tc, 'R6')
        if pct <= -8.0 and not self._in_cooldown(tc, 'R7'):
            alerts.append(('R7', '⬇️逼近跌停', f'跌{pct:.1f}%', 'URGENT', 'REDLINE'))
            self._set_cooldown(tc, 'R7')

        return alerts

    # ── 资金层异动检测 ──
    def _check_fund_alerts(self, tc: str, ff: dict, circ_mv_wan: float) -> list:
        """
        资金异动检测。
        relay v3 起：estimated=False 时用真实外盘内盘数据，阈值更严格可信。
        estimated=True（降级估算）时：阈值收紧50%，且在告警文字里注明"估算"。
        """
        alerts = []
        if not ff:
            return alerts
        main_net  = float(ff.get('main_net', 0))
        main_pct  = float(ff.get('main_pct', 0))
        estimated = bool(ff.get('estimated', True))   # 默认保守：视为估算
        net_vol   = int(ff.get('net_vol', 0))
        net_vol_pct = float(ff.get('net_vol_pct', 0))

        # 真实数据：net_vol_pct > 15% 或绝对净买 > 300万手 认为是大资金
        # 估算数据：阈值收紧到1%（几乎不触发，避免误报）
        if not estimated:
            alert_mv_pct = FUND_ALERT_MV_PCT          # 0.5%
            alert_abs    = 1000                        # 1000万
            est_tag      = ''
        else:
            alert_mv_pct = FUND_ALERT_MV_PCT * 3      # 1.5%（更严，减少估算误报）
            alert_abs    = 3000                        # 3000万（估算时阈值更高）
            est_tag      = '(估算)'

        big_out = (circ_mv_wan > 0 and main_net < 0
                   and abs(main_net) / circ_mv_wan * 100 >= alert_mv_pct)                    or (main_net < -alert_abs)
        if big_out and not self._in_cooldown(tc, 'F1'):
            detail = (f'净流出{main_net:.0f}万{est_tag}'
                      + (f' | 净卖{abs(net_vol_pct):.1f}%成交量' if not estimated and net_vol != 0 else ''))
            alerts.append(('F1', '🚨主力出逃', detail, 'URGENT', 'FUND'))
            self._set_cooldown(tc, 'F1')

        big_in = (circ_mv_wan > 0 and main_net > 0
                  and main_net / circ_mv_wan * 100 >= alert_mv_pct)                   or (main_net > alert_abs)
        if big_in and not self._in_cooldown(tc, 'F2'):
            detail = (f'净流入+{main_net:.0f}万{est_tag}'
                      + (f' | 净买{net_vol_pct:.1f}%成交量' if not estimated and net_vol != 0 else ''))
            alerts.append(('F2', '💰主力大买', detail, 'URGENT', 'FUND'))
            self._set_cooldown(tc, 'F2')

        return alerts

    # ── 6-FIX: 大资金即时推送（不等 AI，第一时间通知）──
    def _push_big_fund_alert(self, name: str, tc: str, snap: dict, ff: dict,
                              action: str, is_position: bool = True):
        """
        主力资金超过绝对阈值时，立刻推送，不进 AI 分析队列。
        action: 'BUY'（大买）或 'SELL'（大出）
        """
        price = float(snap.get('price', 0))
        pre   = float(snap.get('pre_close', 0))
        pct   = (price - pre) / pre * 100 if pre > 0 else 0
        mn    = float(ff.get('main_net', 0)) if ff else 0
        mp    = float(ff.get('main_pct', 0)) if ff else 0
        rn    = float(ff.get('retail_net', 0)) if ff else 0

        estimated  = bool(ff.get('estimated', True)) if ff else True
        nv         = int(ff.get('net_vol', 0)) if ff else 0
        nv_pct     = float(ff.get('net_vol_pct', 0)) if ff else 0
        data_tag   = '' if not estimated else ' ⚠️估算'

        if action == 'BUY':
            title_emoji = '🚀'
            action_cn   = '大资金主力涌入'
            if not estimated and nv != 0:
                detail = f"净主动买+{mn:.0f}万{data_tag} | 外盘超内盘{nv_pct:.1f}%"
            else:
                detail = f"主力净流入+{mn:.0f}万{data_tag} | 净比+{mp:.1f}%"
            advice = "📢 建议：关注量能持续性，若持续流入可考虑跟进"
        else:
            title_emoji = '🚨'
            action_cn   = '大资金主力出逃'
            if not estimated and nv != 0:
                detail = f"净主动卖{mn:.0f}万{data_tag} | 内盘超外盘{abs(nv_pct):.1f}%"
            else:
                detail = f"主力净流出{mn:.0f}万{data_tag} | 净比{mp:.1f}%"
            advice = "⚠️ 建议：警惕出货风险，准备止损"

        pos_tag = "📌[持仓]" if is_position else "👁️[关注]"
        content = (
            f"## {title_emoji} {action_cn} ({datetime.datetime.now().strftime('%H:%M')})\n\n"
            f"**{name}** ({tc}) {pos_tag}\n"
            f"{'🟢' if pct >= 0 else '🔴'} 现价:{price:.2f} | {pct:+.1f}%\n\n"
            f"### 💰 资金详情\n"
            f"{detail}\n"
            + (f"买手:{ff.get('buy_vol',0):,} 卖手:{ff.get('sell_vol',0):,}\n" if not estimated and ff else f"散户:{'+' if rn>0 else ''}{rn:.0f}万\n")
            + f"\n---\n{advice}"
        )
        short_msg = f"{action_cn}：{name} {detail}"
        push_wechat(
            f"{title_emoji} {name} {action_cn} | {pct:+.1f}%",
            content,
        )
        self.push_count += 1
        log(f"🔔 大资金即时推送: {name} {action_cn} {mn:.0f}万")
        # V20 Copilot: 旁路写入事件日志
        try:
            from yoga_copilot_push import append_copilot_event
            append_copilot_event(f"{name} {action_cn}", content, 'RED')
        except Exception:
            pass

    # ── 分层推送处理 ──
    def _handle_alerts(self, position: dict, snap: dict, price_alerts: list, fund_alerts: list, ff: dict):
        tc    = position['ts_code']
        name  = position.get('name', tc)
        price = float(snap.get('price', 0))
        pre   = float(snap.get('pre_close', 0))
        pct   = (price - pre) / pre * 100 if pre > 0 else 0

        realtime, summary = [], []
        for a in price_alerts:
            layer = a[4] if len(a) >= 5 else 'OBSERVE'
            if layer == 'REDLINE':
                realtime.append(a)
            elif layer == 'INFO':
                summary.append(a)
            else:  # OBSERVE: 资金确认
                if ff and self._fund_confirms(tc, a, ff):
                    realtime.append(a)
                else:
                    summary.append(a)

        for a in fund_alerts:
            realtime.append(a)

        # BUG-S10: 限制 summary_queue 长度
        for a in summary:
            if len(self.summary_queue) < MAX_SUMMARY_QUEUE:
                self.summary_queue.append({
                    'time': datetime.datetime.now().strftime('%H:%M'),
                    'name': name, 'ts_code': tc, 'price': price,
                    'pct_chg': pct, 'alert': f"{a[1]}: {a[2]}"
                })

        if realtime:
            ai_result = self._ai_judge(position, snap, realtime, ff)

            # ── V24: 判断回测闭环 —— 记录 AI 判断 ──
            if ai_result:
                try:
                    from jaeger_judgement_logger import log_judgement
                    _alert_summary = '; '.join([f'{a[1]}:{a[2]}' for a in realtime[:3]])
                    log_judgement(
                        source='Sentinel',
                        ts_code=tc,
                        name=name,
                        price=price,
                        pct_chg=pct,
                        alert_type=realtime[0][1] if realtime else '未知',
                        alert_detail=_alert_summary[:200],
                        ai_verdict=ai_result,
                        context={
                            'cost': position.get('buy_price', 0),
                            'stop_loss': position.get('stop_loss', 0),
                            'target': position.get('target', 0),
                            'main_net': ff.get('main_net', 0) if ff else 0,
                            'main_pct': ff.get('main_pct', 0) if ff else 0,
                        }
                    )
                except Exception as _jl_err:
                    pass  # 记录失败不影响主流程
            # ── END V24 ──

            has_urgent = any(a[3] == 'URGENT' for a in realtime)
            now_str    = datetime.datetime.now().strftime('%H:%M')

            # P2-FIX: 规范化消息内容，大资金信息置顶，层次清晰
            lines = [
                f"## {'🚨 紧急预警' if has_urgent else '⚡ 持仓异动'} ({now_str})",
                f"**{name}** ({tc})",
                f"{'🟢' if pct > 0 else '🔴'} 现价:{price:.2f} | {pct:+.1f}%",
            ]
            # 资金信息：URGENT 时强制置顶第4行
            if ff:
                mn   = ff.get('main_net', 0)
                mp   = ff.get('main_pct', 0)
                fund_icon = '💰' if mn > 0 else '💸'
                flow_word = '净流入' if mn > 0 else '净流出'
                lines.append(
                    f"{fund_icon} 主力{flow_word} {fmt_amount(abs(mn))} | 净比{mp:+.1f}% | "
                    f"买入:{position.get('buy_price','?')} 止损:{position.get('stop_loss','?')}"
                )
            else:
                lines.append(f"买入:{position.get('buy_price','?')} 止损:{position.get('stop_loss','?')} 目标:{position.get('target','?')}")

            lines.append("\n### 📋 异动信号")
            for a in realtime:
                emo = '🔴' if a[3] in ('URGENT', 'RED') else ('🟡' if a[3] == 'YELLOW' else '🟢')
                lines.append(f"{emo} **{a[1]}**: {a[2]}")

            if ai_result:
                lines.append(f"\n---\n### 🤖 AI指令\n{ai_result}")

            title_str = (
                f"🚨{name} {realtime[0][1]} {pct:+.1f}%"
                if has_urgent else
                f"⚡{name} {realtime[0][1]} {pct:+.1f}%"
            )

            # P2-FIX: URGENT 走专用通道立即发出，普通走普通通道
            if has_urgent:
                urgent_push_wechat(title_str, '\n'.join(lines))
            else:
                push_wechat(title_str, '\n'.join(lines))
            self.push_count += 1
            # V20 Copilot: 旁路写入事件日志
            try:
                from yoga_copilot_push import append_copilot_event
                _level = 'RED' if has_urgent else 'YELLOW'
                append_copilot_event(title_str, '\n'.join(lines), _level)
            except Exception:
                pass

    def _fund_confirms(self, tc: str, alert: tuple, ff: dict) -> bool:
        if not ff:
            return False
        mn = ff.get('main_net', 0)
        mp = ff.get('main_pct', 0)
        rid = alert[0]
        if rid == 'R3':
            return mn > 0 and mp >= FUND_CONFIRM_NET_PCT
        if rid == 'R4':
            return mn < 0 and mp <= -FUND_CONFIRM_NET_PCT
        if rid in ('R5', 'R8'):
            return abs(mn) >= 300
        if rid == 'R6':
            return mn > 0
        return False

    # ── 定期汇总推送 ──
    def _send_summary(self, snapshots: list, code_pos: dict, code_watch: dict):
        now = datetime.datetime.now()
        if self.last_summary and (now - self.last_summary).total_seconds() < SUMMARY_INTERVAL:
            return
        self.last_summary = now

        lines = [f"## 🛡️ 持仓汇总 ({now.strftime('%H:%M')})"]
        for snap in snapshots:
            raw_c = snap.get('code', '')
            c = raw_c[2:] if raw_c.startswith(('sh', 'sz')) else raw_c  # M3-FIX
            if c not in code_pos:
                continue
            pos   = code_pos[c]
            price = float(snap.get('price', 0))
            pre   = float(snap.get('pre_close', 0))
            pct   = (price - pre) / pre * 100 if pre > 0 else 0
            ff    = self.fund_flow_cache.get(c) or self.fund_flow_cache.get(raw_c)
            # BUG-S2: ff 守卫
            if ff:
                mn = ff.get('main_net', 0)
                status = '✅健康' if mn > 0 else ('⚠️关注' if mn < -500 else '➖平稳')
                # FIX-C4: 汇总里附加 Combat 战斗分
                combat_tag = ''
                if self.combat:
                    try:
                        m = self.combat.latest_metrics.get(c, {})
                        if m:
                            cs = m.get('combat_score', 0)
                            lds = m.get('lds', 50)
                            combat_tag = f" ⚔️{cs}分(LDS:{lds:.0f})"
                    except Exception:
                        pass
                lines.append(f"📌 {pos['name']} {price:.2f}({pct:+.1f}%) {fmt_amount(mn)} {status}{combat_tag}")
            else:
                lines.append(f"📌 {pos['name']} {price:.2f}({pct:+.1f}%)")

        if self.summary_queue:
            lines.append("\n### 📈 关注股异动\n")
            # V17.2fix: 每只股票独立一行, 清晰分类
            for item in self.summary_queue[-10:]:
                name = item.get('name', '')
                code = item.get('code', '')
                ts   = item.get('time', '')
                if 'alert' in item:
                    alert_text = item['alert']
                    # 根据alert内容判断方向
                    if any(k in alert_text for k in ('出逃', '净流出', '跳水', '恐慌')):
                        icon = '🔴'
                    elif any(k in alert_text for k in ('大买', '净流入', '涌入', '抢筹')):
                        icon = '🟢'
                    else:
                        icon = '⚪'
                    lines.append(f"{icon} {name} | {alert_text}")
                else:
                    msg = item.get('msg', '')
                    first_line = msg.split('\n')[0] if msg else ''
                    if any(k in first_line for k in ('出逃', '净流出', '减仓')):
                        icon = '🔴'
                    elif any(k in first_line for k in ('大买', '净流入', '加仓', '涌入')):
                        icon = '🟢'
                    else:
                        icon = '⚪'
                    lines.append(f"{icon} {name} | {first_line}")
            self.summary_queue.clear()

        push_wechat(f"🛡️ 资金汇总 {now.strftime('%H:%M')}", '\n'.join(lines))

    # ══════════════════════════════════════════
    # 主循环
    # ══════════════════════════════════════════
    def run(self):
        # ── PID 文件锁：防止多实例同时运行 ──
        _pid_file = os.path.join(BASE_PATH, '.sentinel.pid')
        self._lock_fp = open(_pid_file, 'w')
        try:
            fcntl.flock(self._lock_fp, fcntl.LOCK_EX | fcntl.LOCK_NB)
            self._lock_fp.write(str(os.getpid()))
            self._lock_fp.flush()
        except IOError:
            print(f"⛔ Sentinel 已有实例运行（PID文件: {_pid_file}），退出")
            self._lock_fp.close()
            return

        log("=" * 55)
        log("🛡️ Jaeger Sentinel V7.1 [加固版] 启动")
        log(f"⏰ {datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")
        log("=" * 55)

        added = auto_link_confirm()
        if added:
            log(f"🔗 自动联动 {added} 只确认标的")

        def _stop(signum, frame):
            self.running = False
            log("🛑 收到停止信号，优雅退出...")
        signal.signal(signal.SIGTERM, _stop)
        signal.signal(signal.SIGINT, _stop)

        data     = load_positions()
        positions = data.get('positions', [])
        watch_list= data.get('watch_list', [])

        # V11.3: ai_focus 已在 load_positions() 中自动合并

        if not positions and not watch_list:
            log("⚠️ 无持仓也无关注标的，退出")
            return

        # FIX-C1: 启动时加载 Combat 均量基线 + 护城河配置
        if self.combat and not self._combat_baseline_loaded:
            try:
                all_ts = [p['ts_code'] for p in positions] +                          [w.get('ts_code','') for w in watch_list if w.get('ts_code')]
                self.combat.load_baseline(all_ts)
                self.combat.load_moat()
                self._combat_baseline_loaded = True
                log(f"⚔️ Combat 基线已加载 ({len(all_ts)} 只)")
            except Exception as e:
                log(f"⚠️ Combat 基线加载失败: {e}", 'WARN')

        push_wechat(
            f"🛡️ Sentinel启动 | {len(positions)}只持仓",
            f"持仓: {', '.join(p['name'] for p in positions)}\n"
            f"监控: 9:25-11:30 / 13:00-15:00 | 轮询{POLL_INTERVAL}s"
        )

        while self.running:
            # ── 非交易时段等待 ──
            if not is_trading_time():
                wait = secs_to_next_session()
                if wait < 0:
                    log("📴 今日交易已结束")
                    self.sentry.reset_daily()
                    if self.radar:
                        self.radar.reset_daily()
                    # push_wechat("📴 哨兵收工", f"今日推送: {self.push_count}条")
                    break
                log(f"💤 非交易时段，{wait/60:.0f}分钟后唤醒...")
                time.sleep(min(wait, 60))
                continue


            # ── V8.2 盘前竞价预判 ────────────────────────────
            try:
                _regime_data = self.regime_filter.load_regime()
                self.premarket.run(positions, watch_list, _regime_data)
            except Exception as _pe:
                pass

                        # ── 盘中指数动态跟踪 ─────────────────────────────
            try:
                _idx_live = self.index_tracker.tick()
                # 将 live 数据注入 regime_params（供止损/仓控使用）
                if _idx_live:
                    self._regime_params.update({
                        "live_score":   _idx_live.get("live_score", 50),
                        "live_regime":  _idx_live.get("live_regime", "OSCILLATION"),
                        "live_desc":    _idx_live.get("live_desc", ""),
                        "index_pcts":   _idx_live.get("index_pcts", {}),
                    })
            except Exception as _ite:
                pass

            # ── V8.2 市场环境滤网：每轮刷新 regime 参数 ───────
            try:
                _regime_data = self.regime_filter.load_regime()
                self._regime_params = self.regime_filter.get_params(_regime_data)
                # 熊市/恐慌市主动推送持仓风险警告（每天一次）
                self.regime_filter.check_and_warn(_regime_data, positions)
            except Exception as _re:
                self._regime_params = {}

            # ── 持仓重载（文件修改时）──
            cur_mtime = os.path.getmtime(CFG.POSITIONS_FILE) if os.path.exists(CFG.POSITIONS_FILE) else 0
            if cur_mtime != self._last_mtime or self.cycle_count % 5 == 1:
                data       = load_positions()
                positions  = data.get('positions', [])
                watch_list = data.get('watch_list', [])
                self._last_mtime = cur_mtime
                new_linked = auto_link_confirm()
                if new_linked:
                    data      = load_positions()
                    positions = data.get('positions', [])
                    # FIX-C5: 持仓变化时重载 Combat 基线
                    if self.combat:
                        try:
                            all_ts = [p['ts_code'] for p in positions] +                                      [w.get('ts_code','') for w in watch_list if w.get('ts_code')]
                            self.combat.load_baseline(all_ts)
                            self.combat.load_moat()
                            log(f"⚔️ Combat 基线更新 ({len(all_ts)} 只)")
                        except Exception as _e:
                            log(f"⚠️ Combat 基线更新失败: {_e}", 'WARN')

            self.cycle_count += 1

            # ── 构建查询列表 ──
            all_codes  = []
            code_pos   = {}
            code_watch = {}
            for p in positions:
                c = code6(p['ts_code'])
                all_codes.append(c)
                code_pos[c] = p
            for w in watch_list:
                c = code6(w.get('ts_code', ''))
                if c and c not in code_pos:
                    all_codes.append(c)
                code_watch[c] = w

            if not all_codes:
                time.sleep(POLL_INTERVAL)
                continue

            # BUG-S1: 行情获取失败不崩溃，等待后继续
            snapshots = fetch_snapshots(all_codes)
            if not snapshots:
                log("⚠️ 行情获取失败，60s后重试", 'WARN')
                time.sleep(POLL_INTERVAL)
                continue

            # BUG-S2: 资金流失败返回 {}，不影响主流程
            fund_flows = fetch_fund_flow_batch(all_codes)
            self.fund_flow_cache = fund_flows

            # ── BUG-S8: 清理 combat 残留缓存 ──
            if self.combat:
                active = set(code_pos) | set(code_watch)
                stale  = [c for c in list(self.combat.latest_metrics.keys()) if c not in active]
                for sc in stale:
                    del self.combat.latest_metrics[sc]

            # ── 战术触发器刷新（每5轮）──
            if self.cycle_count % 5 == 1:
                try:
                    from jaeger_sentinel import parse_tactics_triggers
                    self._tactics = parse_tactics_triggers() or {}
                except:
                    self._tactics = {}

            # ── 处理每只票 ──
            for snap in snapshots:
                raw_c = snap.get('code', '')
                # M3-FIX: relay 返回的 code 可能带 sh/sz 前缀，统一用 6 位纯数字匹配
                c  = raw_c[2:] if raw_c.startswith(('sh', 'sz')) else raw_c
                tc = normalize_code(c)
                ff = fund_flows.get(c) or fund_flows.get(raw_c)  # 两种 key 都试

                self._update_cache(tc, snap, ff)

                # ── 增强告警缓存更新 ────────────────────────
                self.alert_hist.update(c, snap, ff)

                if c in code_pos:
                    pos  = code_pos[c]
                    # BUG-S6: circ_mv 统一转万元
                    circ = float(snap.get('circ_mv', 0))
                    circ_wan = circ * 10000 if circ < 50000 else circ  # 亿→万 兜底

                    # FIX-C2: 实际调用 CombatEngine.scan()，计算四维实时指标
                    if self.combat:
                        try:
                            self.combat.scan(c, snap)   # 结果存入 combat.latest_metrics[c]
                        except Exception as _ce:
                            log(f"⚠️ Combat scan 异常 {c}: {_ce}", 'WARN')

                    # ── V8.2 动态止盈跟踪 ───────────────────────
                    try:
                        _tc6 = c
                        # 检测是否是新持仓
                        if _tc6 not in self._known_positions:
                            self._known_positions.add(_tc6)
                            self.trailing.on_new_position(_tc6)
                        # 运行止盈跟踪检查
                        _trail_alerts = self.trailing.check(
                            _tc6, tc, pos.get('name', c), snap, pos
                        )
                        for _ta in _trail_alerts:
                            _ta_filtered = self.regime_filter.apply_to_alert(
                                _ta, self._regime_params
                            ) if self._regime_params else _ta
                            if _ta_filtered is None:
                                continue
                            _ta_level = _ta_filtered[3]
                            _ta_title = f"{'🚨' if _ta_level=='URGENT' else '📈'}{pos.get('name',c)} {_ta_filtered[1]}"
                            if _ta_level in ('URGENT', 'RED'):
                                try:
                                    urgent_push_wechat(_ta_title, _ta_filtered[2])
                                except Exception:
                                    push_wechat(_ta_title, _ta_filtered[2])
                            else:
                                push_wechat(_ta_title, _ta_filtered[2])
                            self.push_count += 1
                    except Exception as _te:
                        pass

                    # ── V2.0 统一告警入口（持仓）─────────────────
                    enhanced_alerts = check_enhanced_alerts(
                        c, tc, snap, ff, pos, self.alert_hist,
                        circ_wan=circ_wan,
                    )

                    # ── V8.2 regime 滤网 ──────────────────────────
                    if self._regime_params:
                        enhanced_alerts = [
                            _r for _ea in enhanced_alerts
                            for _r in [self.regime_filter.apply_to_alert(_ea, self._regime_params)]
                            if _r is not None
                        ]

                    for ea in enhanced_alerts:
                        ea_level = ea[3]
                        ea_msg   = format_enhanced_alert(ea, pos.get('name', c), tc, snap)
                        ea_title = f"{'🚨' if ea_level == 'URGENT' else '⚡'}{pos.get('name', c)} {ea[1]}"
                        if is_priority_enough_to_push_now(ea_level):
                            try:
                                urgent_push_wechat(ea_title, ea_msg)
                            except Exception:
                                push_wechat(ea_title, ea_msg)
                            self.push_count += 1
                        else:
                            if len(self.summary_queue) < MAX_SUMMARY_QUEUE:
                                self.summary_queue.append({
                                    'time':  datetime.datetime.now().strftime('%H:%M'),
                                    'name':  pos.get('name', c),
                                    'alert': f"{ea[1]}: {ea[2]}",
                                })

                elif c in code_watch:
                    # P4-FIX: 关注列表股票监控大资金行为（不持仓，但大资金涌入/出逃需立刻通知）
                    circ = float(snap.get('circ_mv', 0))
                    circ_wan = circ * 10000 if circ < 50000 else circ

                    # FIX-C2: watch_list 也同步 Combat 指标（为入场时机判断积累数据）
                    if self.combat:
                        try:
                            self.combat.scan(c, snap)
                        except Exception as _ce:
                            pass
                    # ── 增强告警检查（关注股）────────────────────
                    w_name = code_watch[c].get('name', c)
                    enhanced_alerts_w = check_enhanced_alerts(
                        c, tc, snap, ff, None, self.alert_hist,
                        circ_wan=circ_wan,
                    )
                    for ea in enhanced_alerts_w:
                        ea_level = ea[3]
                        if is_priority_enough_to_push_now(ea_level):
                            ea_msg = format_enhanced_alert(ea, w_name, tc, snap)
                            # 非持仓股：不立即推送，统一入队等整点/半点汇总
                            if len(self.summary_queue) < MAX_SUMMARY_QUEUE:
                                self.summary_queue.append({
                                    'name': w_name, 'code': tc,
                                    'msg': ea_msg, 'level': ea_level,
                                })


                    fa = self._check_fund_alerts(tc, ff, circ_wan)

                    # 6-FIX: 关注股超大资金也走即时推送通道
                    if ff:
                        mn_val    = float(ff.get('main_net', 0))
                        mn_abs    = abs(mn_val)
                        mp_abs    = abs(float(ff.get('main_pct', 0)))
                        estimated = bool(ff.get('estimated', True))
                        nv_pct    = abs(float(ff.get('net_vol_pct', 0)))
                        if not estimated:
                            is_big = (nv_pct >= 20.0 or mn_abs >= BIG_FUND_ABS_WAN or
                                      (circ_wan > 0 and mp_abs >= BIG_FUND_MV_PCT))
                        else:
                            is_big = mn_abs >= BIG_FUND_ABS_WAN * 3
                        big_key = 'BIG_IN' if mn_val > 0 else 'BIG_OUT'
                        w = code_watch[c]
                        if is_big and not self._in_cooldown(tc, big_key):
                            # 非持仓股：大资金也入队，不立即推送
                            action_cn = '💰主力大买' if mn_val > 0 else '🚨主力出逃'
                            q_msg = f"{action_cn} {mn_val/10000:.1f}亿 占比{mp_abs:.1f}%"
                            if len(self.summary_queue) < MAX_SUMMARY_QUEUE:
                                self.summary_queue.append({
                                    'name': w.get('name', c), 'code': tc,
                                    'msg': q_msg, 'level': 'HIGH',
                                })
                            self._set_cooldown(tc, big_key)

                        # 关注股普通异动：只在整点或半点推送（大资金异动不受此限制）
                        if fa:
                            w      = code_watch[c]
                            wname  = w.get('name', c)
                            price  = float(snap.get('price', 0))
                            pre    = float(snap.get('pre_close', 0))
                            pct    = (price - pre) / pre * 100 if pre > 0 else 0
                            now_s  = datetime.datetime.now().strftime('%H:%M')
                            # P2-FIX: 规范化消息格式，资金数据醒目
                            lines  = [
                                f"## 👁️ 关注股大资金异动 ({now_s})",
                                f"**{wname}** ({tc})",
                                f"{'🟢' if pct > 0 else '🔴'} 现价:{price:.2f} | {pct:+.1f}%",
                            ]
                            if ff:
                                mn = ff.get('main_net', 0)
                                mp = ff.get('main_pct', 0)
                                flow_word = '净流入' if mn > 0 else '净流出'
                                fund_icon = '💰' if mn > 0 else '💸'
                                lines.append(
                                    f"{fund_icon} 主力{flow_word} {fmt_amount(abs(mn))} | 净比{mp:+.1f}%"
                                )
                            lines.append("\n### 📋 触发信号")
                            for a in fa:
                                emo = '🔴' if a[3] in ('URGENT', 'RED') else '🟢'
                                lines.append(f"{emo} **{a[1]}**: {a[2]}")
                            lines.append("\n📌 [关注中，未持仓 — 如需操作请手动确认]")
                            # P2-FIX: 关注股大资金也走 urgent 通道
                            # 非持仓股：入队，等整点/半点汇总推送
                            if len(self.summary_queue) < MAX_SUMMARY_QUEUE:
                                # V13.1d: 构建简洁摘要（汇总只取第一行，需含资金数据）
                                _q_parts = []
                                if ff:
                                    _mn = ff.get('main_net', 0)
                                    _mp = ff.get('main_pct', 0)
                                    _fw = '净流入' if _mn > 0 else '净流出'
                                    _fi = '💰' if _mn > 0 else '💸'
                                    _q_parts.append(f"{_fi} 主力{_fw} {fmt_amount(abs(_mn))} 净比{_mp:+.1f}%")
                                for _a in fa[:2]:
                                    _q_parts.append(_a[1])
                                _q_msg = ' | '.join(_q_parts) if _q_parts else '异动信号'
                                self.summary_queue.append({
                                    'name': wname, 'code': tc,
                                    'msg': _q_msg, 'level': 'HIGH',
                                })

            # ── 定期汇总 ──
            self._send_summary(snapshots, code_pos, code_watch)

            # ── 心跳日志（每5轮）──
            if self.cycle_count % 5 == 0:
                summary = []
                for snap in snapshots:
                    raw_c = snap.get('code', '')
                    c = raw_c[2:] if raw_c.startswith(('sh', 'sz')) else raw_c
                    if c in code_pos:
                        price = float(snap.get('price', 0))
                        pre   = float(snap.get('pre_close', 0))
                        pct   = (price - pre) / pre * 100 if pre > 0 else 0
                        ff_c  = fund_flows.get(c) or fund_flows.get(raw_c)
                        fund  = f"(资金{fmt_amount(ff_c.get('main_net',0))})" if ff_c else ''
                        summary.append(f"{code_pos[c]['name']}{pct:+.1f}%{fund}")
                if summary:
                    log(f"💓 心跳 | {' | '.join(summary)}")

            # ── V10: 5分钟K线增强（jaeger_sentinel_kline.py） ───────
            try:
                if not hasattr(self, '_kline_enhancer'):
                    from jaeger_sentinel_kline import SentinelKlineEnhancer
                    self._kline_enhancer = SentinelKlineEnhancer()
                for _snap_k in snapshots:
                    _raw_ck = _snap_k.get('code', '')
                    _ck = _raw_ck[2:] if _raw_ck.startswith(('sh', 'sz')) else _raw_ck
                    _tck = normalize_code(_ck)
                    _ff_k = fund_flows.get(_ck) or fund_flows.get(_raw_ck)
                    _is_pos_k = (_ck in code_pos)
                    _item_k = code_pos.get(_ck, code_watch.get(_ck, {}))
                    _ka = self._kline_enhancer.check(_ck, _tck, _snap_k, _item_k, is_position=_is_pos_k)
                    if _ka:
                        _pos_k = code_pos.get(_ck, {})
                        self._handle_alerts(_pos_k, _snap_k, _ka, [], _ff_k)
            except Exception as _ke:
                pass  # 增强模块失败不影响主流程
            # ── END V10 ───────────────────────────────────────────────

            # WatchlistSentry 心跳
            self.sentry.tick()

            # NewsRadar 心跳（每5分钟轮询新闻）
            if self.radar:
                try:
                    _pos_list = list(code_pos.values()) if 'code_pos' in dir() else []
                    self.radar.tick(_pos_list, watch_list)
                except Exception as _rte:
                    log(f"NewsRadar tick 异常: {_rte}", 'WARN')
            time.sleep(POLL_INTERVAL)

        log("🛡️ Sentinel 已停止")


# ══════════════════════════════════════════════
# 入口
# ══════════════════════════════════════════════
def _cmd_t(argv):
    import datetime, json
    try:
        import requests as _req
    except ImportError:
        _req = None
    if len(argv) < 5:
        print('❌ 用法: python3 jaeger_sentinel.py t <代码> <买入价> <卖出价>')
        return
    raw  = argv[2]
    buy  = float(argv[3])
    sell = float(argv[4])
    tc    = normalize_code(raw)
    code6 = tc.split(".")[0]

    name = code6
    if _req:
        try:
            r = _req.post(
                CFG.RELAY_URL + "/api/snapshot/batch",
                json={"codes": [code6]},
                headers={"X-Auth-Token": CFG.RELAY_SECRET},
                timeout=8
            )
            if r.status_code == 200:
                snaps = r.json().get("data", [])
                if snaps:
                    name = snaps[0].get("name", code6) or code6
        except Exception:
            pass

    data = load_positions()
    if "closed_positions" not in data:
        data["closed_positions"] = []

    now_s = datetime.datetime.now().strftime("%Y-%m-%d %H:%M")
    pnl   = round((sell - buy) / buy * 100, 2) if buy > 0 else 0.0

    data["closed_positions"].append({
        "ts_code":    tc,
        "name":       name,
        "buy_price":  buy,
        "exit_price": sell,
        "add_time":   now_s,
        "exit_time":  now_s,
        "source":     "manual_t",
        "stop_loss":  0.0,
        "target":     0.0,
        "pnl_pct":    pnl,
        "status":     "closed",
    })
    save_positions(data)

    flag = "✅ 盈利" if pnl > 0 else ("❌ 亏损" if pnl < 0 else "➖ 持平")
    print(f"{flag}  {name}({tc})  买入:{buy} → 卖出:{sell}  盈亏:{pnl:+.2f}%")
    print(f"   已写入 closed_positions，下次回测自动纳入统计")


if __name__ == '__main__':
    # t 命令拦截（在 argparse 之前）
    if len(sys.argv) > 1 and sys.argv[1] == 't':
        _cmd_t(sys.argv)
        sys.exit(0)
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument('cmd', nargs='?', default='run', choices=['run', 'status', 'add', 'delete', 't'])
    parser.add_argument('code', nargs='?', default='')
    parser.add_argument('price', nargs='?', default='', help='买入成本价')  # V22.2
    parser.add_argument('quantity', nargs='?', default='', help='持仓数量')  # V22.2
    args = parser.parse_args()

    if args.cmd == 'run':
        SentinelEngine().run()
    elif args.cmd == 'status':
        data = load_positions()
        print(json.dumps(data, ensure_ascii=False, indent=2))
    elif args.cmd == 'add' and args.code:
        tc    = normalize_code(args.code)
        code6 = tc.split('.')[0]
        data  = load_positions()
        if any(p['ts_code'] == tc for p in data['positions']):
            print(f"⚠️ {tc} 已存在")
        else:
            # 尝试从 relay 获取实时价格和名称
            name      = code6
            buy_price = 0.0
            quantity  = 0
            try:
                import requests as _req
                r = _req.post(
                    f"{CFG.RELAY_URL}/api/snapshot/batch",
                    json={'codes': [code6]},
                    headers={'X-Auth-Token': CFG.RELAY_SECRET},
                    timeout=8
                )
                if r.status_code == 200:
                    snaps = r.json().get('data', [])
                    if snaps:
                        name      = snaps[0].get('name', code6) or code6
                        buy_price = float(snaps[0].get('price', 0) or 0)
            except Exception:
                pass

            # V22.2: 优先使用用户指定的成本价和数量
            if args.price:
                try:
                    buy_price = float(args.price)
                except ValueError:
                    print(f"⚠️ 成本价格式错误: {args.price}")
            if args.quantity:
                try:
                    quantity = int(args.quantity)
                except ValueError:
                    print(f"⚠️ 数量格式错误: {args.quantity}")

            stop_loss = round(buy_price * 0.97, 2) if buy_price > 0 else 0.0
            target    = round(buy_price * 1.05, 2) if buy_price > 0 else 0.0

            pos_entry = {
                'ts_code':   tc,
                'name':      name,
                'buy_price': buy_price,
                'stop_loss': stop_loss,
                'target':    target,
                'add_time':  datetime.datetime.now().strftime('%Y-%m-%d %H:%M'),
                'source':    'manual',
            }
            if quantity > 0:
                pos_entry['quantity'] = quantity

            data['positions'].append(pos_entry)
            save_positions(data)

            # V17.4: 同步到 yoga_state.json → sentry 自动联动
            _sync_yoga_state_positions(data['positions'])

            print(f"✅ 已添加持仓: {name} ({tc})")
            print(f"   买入价:{buy_price} | 止损:{stop_loss} | 目标:{target}")
            if quantity > 0:
                print(f"   数量:{quantity}股 | 市值:{buy_price * quantity:.0f}元")
            print(f"   🔗 已同步到 live_sentry 实时监控")

    elif args.cmd == 'delete' and args.code:
        tc    = normalize_code(args.code)
        code6 = tc.split('.')[0]
        data  = load_positions()

        target_pos = next((p for p in data['positions'] if p['ts_code'] == tc), None)
        before     = len(data['positions'])
        data['positions']  = [p for p in data['positions']  if p['ts_code'] != tc]
        data['watch_list'] = [w for w in data.get('watch_list', []) if w.get('ts_code') != tc]

        if len(data['positions']) < before:
            # 归档到 closed_positions（供回测使用）
            if target_pos:
                exit_price = float(target_pos.get('buy_price', 0))
                try:
                    import requests as _req
                    r = _req.post(
                        f"{CFG.RELAY_URL}/api/snapshot/batch",
                        json={'codes': [code6]},
                        headers={'X-Auth-Token': CFG.RELAY_SECRET},
                        timeout=8
                    )
                    if r.status_code == 200:
                        snaps = r.json().get('data', [])
                        if snaps:
                            p = float(snaps[0].get('price', 0) or 0)
                            if p > 0:
                                exit_price = p
                except Exception:
                    pass

                buy_p   = float(target_pos.get('buy_price', 0))
                pnl_pct = round((exit_price - buy_p) / buy_p * 100, 2) if buy_p > 0 else 0.0

                if 'closed_positions' not in data:
                    data['closed_positions'] = []
                data['closed_positions'].append({
                    **target_pos,
                    'exit_time':  datetime.datetime.now().strftime('%Y-%m-%d %H:%M'),
                    'exit_price': exit_price,
                    'pnl_pct':    pnl_pct,
                    'status':     'closed',
                })
                print(f"✅ 已删除并归档: {target_pos.get('name', tc)} ({tc})")
                print(f"   周期: {target_pos.get('add_time','?')} → {datetime.datetime.now().strftime('%Y-%m-%d %H:%M')}")
                print(f"   买入:{buy_p} → 退出:{exit_price} | 盈亏:{pnl_pct:+.2f}%")
            else:
                print(f"✅ 已删除 {tc}")
            save_positions(data)

            # V17.4: 同步到 yoga_state.json → sentry 自动联动
            _sync_yoga_state_positions(data['positions'])
            print(f"   🔗 已同步到 live_sentry 实时监控")
        else:
            print(f"⚠️ 未找到 {tc}")


# ─── t 命令：录入真实交易供回测 ───
if __name__ == "__main__" and len(sys.argv) > 1 and sys.argv[1] == "t":
    _cmd_t(sys.argv)
    sys.exit(0)
