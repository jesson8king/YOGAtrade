#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
============================================================
📡 jaeger_sentinel_kline.py  V10 — Sentinel 5分钟K线增强模块
============================================================
设计原则：
  本模块作为 jaeger_sentinel.py 的「可插拔增强包」
  Sentinel 主体通过 try import 加载本模块，不修改主体代码
  如果本模块不可用，Sentinel 优雅降级到原有逻辑

接入点（在 jaeger_sentinel.py 主循环末尾 try import 即可）：
  try:
      from jaeger_sentinel_kline import SentinelKlineEnhancer
      _kline_enhancer = SentinelKlineEnhancer()
  except ImportError:
      _kline_enhancer = None

主循环中调用：
  if _kline_enhancer:
      extra_alerts = _kline_enhancer.check(c, tc, snap, position_or_watchitem)
      # extra_alerts 格式与 _check_price_alerts 完全兼容

功能说明：
  1. R8_ENTRY_SIGNAL  —— 关注股(watch_list)放量突破入场信号
     watch_list中的股票进入entry_zone + 5分钟K线break_up → 立即推送买入提醒
     比Confirm更实时（Confirm每10分钟轮询，本模块每轮Sentinel轮询都检查）

  2. R9_KLINE_CONFIRM —— 持仓股5分钟K线健康确认
     R3急涨/R4急跌时，附加5分钟K线趋势作为辅助判断
     trend_5m=down时，急涨告警升级为URGENT（可能出货信号）
     trend_5m=up时，急跌告警降级为OBSERVE（可能是洗盘）

  3. R10_WATCH_BREAKOUT —— 关注股放量突破监控
     watch_list中的股票：成交量突然放大2x + 价格突破前高 → 买入提醒
     利用5分钟K线确认突破真实性，减少假突破噪音

冷却配置（不重复告警）：
  R8: 600s（10分钟）
  R9: 120s（2分钟，K线辅助判断更新快）
  R10: 300s（5分钟）
============================================================
"""

import time
import datetime
from collections import defaultdict

try:
    from jaeger_core import (
        log, push_wechat, normalize_code,
        relay_get_kline_minute, relay_get_kline_realtime_check
    )
    CORE_OK = True
except ImportError:
    CORE_OK = False
    def log(msg, **kw): print(f"[SentinelKline] {msg}", flush=True)
    def push_wechat(t, c, **kw): pass
    def normalize_code(c): return c
    def relay_get_kline_minute(codes, **kw): return {}
    def relay_get_kline_realtime_check(code, **kw):
        return {'code': code, 'bars': [], 'latest_close': 0,
                'vol_ratio_5m': 0, 'is_active': False, 'trend_5m': 'flat', 'break_up': False}

MODULE = 'SentinelKline'

# 批量K线缓存（减少API调用：每只每30秒最多调用一次）
_kline_cache: dict = {}       # {code: {'data': dict, 'ts': float}}
_KLINE_CACHE_TTL = 30         # 秒

# 冷却表（防止重复告警）
_cooldown: dict = defaultdict(dict)  # {code: {alert_type: expiry_ts}}


def _get_cooldown_secs(alert_type: str) -> int:
    return {'R8': 600, 'R9': 120, 'R10': 300}.get(alert_type, 300)


def _in_cooldown(code: str, alert_type: str) -> bool:
    return time.time() < _cooldown[code].get(alert_type, 0)


def _set_cooldown(code: str, alert_type: str):
    _cooldown[code][alert_type] = time.time() + _get_cooldown_secs(alert_type)


def _get_kline(code: str) -> dict:
    """带缓存的5分钟K线获取（30秒TTL，避免频繁调用）"""
    now = time.time()
    cached = _kline_cache.get(code)
    if cached and (now - cached['ts']) < _KLINE_CACHE_TTL:
        return cached['data']
    data = relay_get_kline_realtime_check(code, module=MODULE)
    _kline_cache[code] = {'data': data, 'ts': now}
    return data


# ============================================================
# 增强器主类
# ============================================================

class SentinelKlineEnhancer:
    """
    Sentinel 5分钟K线增强模块。

    用法：
        enhancer = SentinelKlineEnhancer()

        # 在 Sentinel 主循环中，处理每只票时调用：
        alerts = enhancer.check(code6, ts_code, snap, item)
        # alerts 格式与 _check_price_alerts 返回的 list 相同：
        # [(alert_id, title, detail, level, layer), ...]
    """

    def __init__(self):
        self._last_batch_ts = 0
        log("✅ [SentinelKline] 5分钟K线增强模块已加载", module=MODULE)

    def check(self, code: str, ts_code: str, snap: dict,
              item: dict, is_position: bool = True) -> list:
        """
        对单只股票做5分钟K线增强检查。

        参数：
            code       : 6位股票代码
            ts_code    : 带后缀代码（如 000001.SZ）
            snap       : 实时快照dict（来自relay）
            item       : 持仓或关注列表的条目dict
            is_position: True=持仓，False=watch_list

        返回：
            [(alert_id, title, detail, level, layer), ...]
            level: 'URGENT' / 'RED' / 'YELLOW' / 'GREEN' / 'INFO'
            layer: 'REDLINE' / 'FUND' / 'OBSERVE' / 'INFO'
        """
        alerts = []

        try:
            price = float(snap.get('price', 0) or 0)
            pre   = float(snap.get('pre_close', 0) or 0)
            if price <= 0 or pre <= 0:
                return alerts

            pct = (price - pre) / pre * 100

            if is_position:
                # 持仓：R9 K线辅助判断（与R3/R4联动）
                alerts += self._check_position_kline(code, ts_code, snap, item, price, pre, pct)
            else:
                # 关注：R8 入场信号 + R10 突破监控
                alerts += self._check_watchlist_kline(code, ts_code, snap, item, price, pre, pct)

        except Exception as e:
            log(f"⚠️ SentinelKline.check 异常 {code}: {e}", module=MODULE)

        return alerts

    # ── 持仓：K线辅助判断 ─────────────────────────────────

    def _check_position_kline(self, code, ts_code, snap, pos, price, pre, pct) -> list:
        """
        R9：持仓股5分钟K线辅助判断
        仅在价格涨跌幅达到告警边界时才拉K线（节省API调用）
        """
        alerts = []

        # 只在接近R3/R4触发边界时才拉K线（±2.5%~±4%之间）
        if abs(pct) < 2.0:
            return alerts

        if _in_cooldown(code, 'R9'):
            return alerts

        kline = _get_kline(code)
        if not kline or not kline.get('bars'):
            return alerts

        trend    = kline.get('trend_5m', 'flat')
        vol_r    = kline.get('vol_ratio_5m', 0)
        break_up = kline.get('break_up', False)

        if pct >= 2.5:
            # 价格急涨 + 5分钟趋势向下 → 可能是出货拉高，升级告警
            if trend == 'down' and vol_r > 1.5:
                alerts.append((
                    'R9',
                    '⚠️急涨异常',
                    f'涨{pct:.1f}%但5m趋势向下(量比{vol_r:.1f}x)，警惕出货',
                    'RED', 'OBSERVE'
                ))
                _set_cooldown(code, 'R9')
            elif break_up:
                # 放量突破确认，信号加强
                alerts.append((
                    'R9',
                    '🚀放量突破',
                    f'涨{pct:.1f}% + 5m放量突破(量比{vol_r:.1f}x)，强势',
                    'GREEN', 'INFO'
                ))
                _set_cooldown(code, 'R9')

        elif pct <= -2.5:
            # 价格急跌 + 5分钟趋势向上 → 可能是洗盘，降级告警
            if trend == 'up' and vol_r < 1.3:
                alerts.append((
                    'R9',
                    '🧹疑似洗盘',
                    f'跌{pct:.1f}%但5m趋势向上(量比{vol_r:.1f}x)，可能是洗盘',
                    'YELLOW', 'INFO'
                ))
                _set_cooldown(code, 'R9')
            elif trend == 'down' and vol_r > 1.8:
                # 放量下跌，可能真跌
                alerts.append((
                    'R9',
                    '🚨放量下跌',
                    f'跌{pct:.1f}% + 5m放量下跌(量比{vol_r:.1f}x)，注意止损',
                    'RED', 'OBSERVE'
                ))
                _set_cooldown(code, 'R9')

        return alerts

    # ── 关注股：入场信号 + 突破监控 ──────────────────────────

    def _check_watchlist_kline(self, code, ts_code, snap, watch, price, pre, pct) -> list:
        """
        R8：关注股进入入场区间 + 5分钟K线break_up → 买入提醒
        R10：关注股放量突破前高 → 买入提醒
        """
        alerts = []

        entry_zone_low  = float(watch.get('entry_zone_low',  watch.get('watch_price', 0)) or 0)
        entry_zone_high = float(watch.get('entry_zone_high', watch.get('watch_price', 0)) or 0)
        stop_loss       = float(watch.get('stop_loss', 0) or 0)

        # R8：价格进入入场区间时检查K线
        if (entry_zone_low > 0 and entry_zone_high > 0 and
                entry_zone_low <= price <= entry_zone_high * 1.02):

            if _in_cooldown(code, 'R8'):
                return alerts

            kline = _get_kline(code)
            if kline:
                trend    = kline.get('trend_5m', 'flat')
                vol_r    = kline.get('vol_ratio_5m', 0)
                break_up = kline.get('break_up', False)

                if break_up:
                    # 放量突破入场区间：最强信号
                    name = watch.get('name', code)
                    alerts.append((
                        'R8',
                        '🚀入场区间+放量突破',
                        (f"现价{price:.2f}进入入场区间[{entry_zone_low}-{entry_zone_high}] "
                         f"+ 5m放量突破(量比{vol_r:.1f}x) | 止损{stop_loss}"),
                        'URGENT', 'REDLINE'
                    ))
                    _set_cooldown(code, 'R8')

                    # 独立推送（不走AI分析队列，第一时间通知）
                    self._push_entry_signal(code, ts_code, name, price,
                                            entry_zone_low, entry_zone_high,
                                            stop_loss, vol_r, watch)

                elif trend == 'up' and vol_r >= 1.2:
                    # 进入区间 + 量能健康：良好信号
                    alerts.append((
                        'R8',
                        '✅入场区间+量能健康',
                        (f"现价{price:.2f}进入入场区间[{entry_zone_low}-{entry_zone_high}] "
                         f"量比{vol_r:.1f}x 趋势向上 | 止损{stop_loss}"),
                        'GREEN', 'OBSERVE'
                    ))
                    _set_cooldown(code, 'R8')

        # R10：放量突破监控（不限于入场区间内）
        # 价格涨幅3%+，同时5分钟K线break_up → 监控通知
        elif pct >= 3.0 and not _in_cooldown(code, 'R10'):
            kline = _get_kline(code)
            if kline and kline.get('break_up'):
                vol_r = kline.get('vol_ratio_5m', 0)
                name  = watch.get('name', code)
                alerts.append((
                    'R10',
                    '📈放量突破监控',
                    f"涨{pct:.1f}% + 5m放量突破(量比{vol_r:.1f}x) | 当前价{price:.2f}",
                    'YELLOW', 'OBSERVE'
                ))
                _set_cooldown(code, 'R10')

        return alerts

    def _push_entry_signal(self, code: str, ts_code: str, name: str,
                            price: float, ez_lo: float, ez_hi: float,
                            stop_loss: float, vol_ratio: float, watch: dict):
        """关注股放量突破入场区间：独立微信推送"""
        entry_mid = (ez_lo + ez_hi) / 2
        target    = float(watch.get('target', watch.get('target_1', 0)) or 0)
        source    = watch.get('source', '未知')
        gain_pct  = round((target / price - 1) * 100, 1) if target > 0 else 0
        sl_pct    = round((price - stop_loss) / price * 100, 1) if stop_loss > 0 else 0

        content = (
            f"## 🚀 关注股放量突破入场区间\n\n"
            f"**{name}** ({ts_code})\n"
            f"{'🟢'} 现价:**{price:.2f}** | 进入入场区间[{ez_lo}-{ez_hi}]\n\n"
            f"### 📊 5分钟K线确认\n"
            f"量比 **{vol_ratio:.1f}x** | 连续阳线放量突破 ✅\n\n"
            f"### 📍 交易参考\n"
            f"- 止损: {stop_loss}(-{sl_pct}%)\n"
            + (f"- 目标: {target}(+{gain_pct}%)\n" if target > 0 else "")
            + f"\n来源: {source} | ⏰ {datetime.datetime.now().strftime('%H:%M')}\n\n"
            f"⚡ 建议立即确认是否买入"
        )
        push_wechat(
            f"🚀 买入信号 | {name} | 5m放量突破入场区",
            content,
            module=MODULE
        )


# ============================================================
# Sentinel主循环集成补丁
# ============================================================
# 在 jaeger_sentinel.py 中，在主循环处理每只票的代码段末尾，
# 添加以下代码（约在第 1050 行附近，处理完 pa/fa 告警之后）：
#
# ── V10 增强：5分钟K线信号 ────────────────────────────────
# try:
#     if not hasattr(self, '_kline_enhancer'):
#         from jaeger_sentinel_kline import SentinelKlineEnhancer
#         self._kline_enhancer = SentinelKlineEnhancer()
#     _ka = self._kline_enhancer.check(
#         c, tc, snap, pos if c in code_pos else code_watch.get(c, {}),
#         is_position=(c in code_pos)
#     )
#     if _ka:
#         self._handle_alerts(pos if c in code_pos else {}, snap, _ka, [], ff)
# except Exception as _ke:
#     pass
# ── END V10 ───────────────────────────────────────────────

INTEGRATION_SNIPPET = '''
# ── V10: 5分钟K线增强（jaeger_sentinel_kline.py） ────────
try:
    if not hasattr(self, '_kline_enhancer'):
        from jaeger_sentinel_kline import SentinelKlineEnhancer
        self._kline_enhancer = SentinelKlineEnhancer()
    _is_pos = (c in code_pos)
    _item   = code_pos.get(c, code_watch.get(c, {})) if _is_pos else code_watch.get(c, {})
    _ka = self._kline_enhancer.check(c, tc, snap, _item, is_position=_is_pos)
    if _ka:
        _pos_or_empty = code_pos.get(c, {}) if _is_pos else {}
        if _pos_or_empty or _ka:  # watch_list告警直接推送
            self._handle_alerts(_pos_or_empty, snap, _ka, [], ff)
except Exception as _ke:
    pass  # 增强模块失败不影响主流程
# ── END V10 ──────────────────────────────────────────────
'''


if __name__ == '__main__':
    # 独立测试
    print("SentinelKline V10 测试")
    enhancer = SentinelKlineEnhancer()

    # 模拟关注股数据
    fake_snap = {'price': 15.5, 'pre_close': 15.0, 'code': '000001'}
    fake_watch = {
        'ts_code':         '000001.SZ',
        'name':            '平安银行',
        'entry_zone_low':  15.3,
        'entry_zone_high': 15.8,
        'stop_loss':       14.8,
        'target':          16.5,
        'source':          'trend_rider'
    }

    alerts = enhancer.check('000001', '000001.SZ', fake_snap, fake_watch, is_position=False)
    print(f"关注股告警: {len(alerts)} 条")
    for a in alerts:
        print(f"  [{a[3]}] {a[1]}: {a[2]}")

    print("\n集成代码片段（复制到 jaeger_sentinel.py 主循环）:")
    print(INTEGRATION_SNIPPET)
