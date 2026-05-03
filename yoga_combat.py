"""
yoga_combat.py — CombatEngine v3
盘中实时战斗引擎：LDS / RVOL / OBI / VWAP 四维指标体系

指标定义：
  LDS  (Long-short Drive Strength) 多空驱动强度
       = 外盘占比 × 100
       = buy_vol / (buy_vol + sell_vol) × 100
       范围 0-100，>50 多方主导，>65 强攻击信号，<50 空方主导，<35 危险

  RVOL (Relative Volume) 相对成交量
       = 当前成交量 / 历史同期基线均量
       >2.0 量能异常放大（主力介入），<0.5 严重缩量

  OBI  (Order Book Imbalance) 订单薄失衡
       = (buy_vol - sell_vol) / (buy_vol + sell_vol)
       范围 -1 到 +1，正数=主动买压大，负数=主动卖压大
       obi_smooth = 最近 N 个 OBI 的指数移动平均

  VWAP (Volume Weighted Average Price) 成交量加权均价
       = 累计(price × volume) / 累计volume
       price > vwap → 多方占优；price < vwap → 空方占优

综合战斗分 combat_score (0-100)：
  = W_LDS × lds_norm + W_RVOL × rvol_norm + W_VWAP × vwap_norm + W_OBI × obi_norm

信号体系：
  LDS_ATTACK  : LDS > 65%，多方强势进攻
  LDS_WEAK    : LDS < 35%，多方明显弱势
  RVOL_SURGE  : RVOL > 2.0，量能异常放大
  OBI_SHIELD  : obi_smooth > 0.3，买盘持续压制卖盘（护盘/吸筹）
  OBI_HEAVY   : obi_smooth < -0.3，卖盘持续压制买盘（出货）
  BELOW_VWAP  : price < vwap，价格处于弱势区

Moat（护城河）：
  由用户/AI设定的价格支撑/压力区间 [moat_low, moat_high]
  触碰 moat_low 且 OBI_SHIELD → DEFENDING（主力在守支撑）
  跌穿 moat_low 且 OBI_HEAVY  → BREACHED（支撑被攻破）

数据来源：
  relay /api/snapshot/full  → price, volume, buy_vol, sell_vol, amount
  tushare daily (前日收盘)   → vol_baseline（5日均量）

作者: YOGA V7.0 系统重建版
"""

import os
import json
import time
import datetime
import threading
import requests
from collections import deque, defaultdict

# ══════════════════════════════════════════════════════════
# 常量
# ══════════════════════════════════════════════════════════

OBI_SMOOTH_SIZE = 10      # OBI 平滑窗口（最近10个轮询周期）

# 战斗分权重（合计 = 1.0）
W_LDS  = 0.35
W_RVOL = 0.20
W_VWAP = 0.20
W_OBI  = 0.25

# 信号阈值
LDS_ATTACK_THRESH  = 65.0   # LDS > 65 → 多方进攻
LDS_WEAK_THRESH    = 35.0   # LDS < 35 → 多方弱势
RVOL_SURGE_THRESH  = 2.0    # RVOL > 2.0 → 量能异常
OBI_SHIELD_THRESH  = 0.30   # OBI_smooth > 0.3 → 护盘
OBI_HEAVY_THRESH   = -0.30  # OBI_smooth < -0.3 → 出货

# 基线天数
BASELINE_DAYS = 10          # 用近10个交易日的均量作为基线

# moat 默认配置文件路径（相对于 BASE_PATH/output/）
MOAT_CONFIG_FILE = 'moat_config.json'


# ══════════════════════════════════════════════════════════
# 工具函数
# ══════════════════════════════════════════════════════════

def _safe_float(val, default=0.0) -> float:
    try:
        return float(val) if val not in (None, '', 'nan') else default
    except (ValueError, TypeError):
        return default


def _safe_int(val, default=0) -> int:
    try:
        return int(float(val)) if val not in (None, '') else default
    except (ValueError, TypeError):
        return default


def _clamp(v: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, v))


# ══════════════════════════════════════════════════════════
# CombatEngine
# ══════════════════════════════════════════════════════════

class CombatEngine:
    """
    盘中实时战斗引擎。

    用法：
      from yoga_combat import CombatEngine
      combat = CombatEngine(relay_url, relay_secret)
      combat.load_baseline(ts_codes)   # 启动时加载均量基线
      combat.load_moat()               # 加载护城河配置

      # 主循环里
      snap = ...  # 来自 relay /api/snapshot/full 的单只股票快照
      metrics = combat.scan(code, snap)
      score = metrics['combat_score']  # 0-100

      # 生成 AI prompt 上下文
      text = combat.format_for_prompt(code)
    """

    def __init__(self, relay_url: str, relay_secret: str = '',
                 base_path: str = '', tushare_token: str = ''):
        self.relay_url    = relay_url.rstrip('/')
        self.relay_secret = relay_secret
        self.base_path    = base_path
        self.ts_token     = tushare_token

        self._session = requests.Session()
        self._session.headers.update({
            'X-Auth-Token': relay_secret,
            'Content-Type': 'application/json',
        })

        # 均量基线：{6位代码: avg_vol（手/日）}
        self.vol_baseline: dict[str, float] = {}

        # OBI 平滑缓冲：{6位代码: deque(maxlen=OBI_SMOOTH_SIZE)}
        self.obi_buffer: dict[str, deque] = defaultdict(
            lambda: deque(maxlen=OBI_SMOOTH_SIZE)
        )

        # VWAP 累计状态：{6位代码: {'cum_pv': float, 'cum_v': float}}
        self._vwap_state: dict[str, dict] = {}

        # 最新指标缓存：{6位代码: metrics_dict}
        self.latest_metrics: dict[str, dict] = {}

        # 护城河配置：{6位代码: {'moat_low': float, 'moat_high': float}}
        self.moat_cfg: dict[str, dict] = {}

        self._lock = threading.Lock()

    # ── 数据加载 ─────────────────────────────────────────

    def load_baseline(self, ts_codes: list[str]) -> None:
        """
        加载近 BASELINE_DAYS 日的均量作为 RVOL 基线。
        优先从 tushare 获取；失败时从 relay 当日快照推算（降级）。
        """
        if not ts_codes:
            return

        codes_6 = [c.split('.')[0] for c in ts_codes]

        # 尝试 tushare
        if self.ts_token:
            try:
                self._load_baseline_tushare(ts_codes, codes_6)
                return
            except Exception as e:
                print(f'[Combat] tushare baseline 失败，降级relay: {e}')

        # 降级：用 relay 当日快照的 volume 作为粗基线
        self._load_baseline_relay(codes_6)

    def _load_baseline_tushare(self, ts_codes: list[str], codes_6: list[str]) -> None:
        """从 tushare 拉取近 N 日日线 vol，计算均量"""
        import tushare as ts
        pro = ts.pro_api(self.ts_token)

        end_date   = (datetime.date.today() - datetime.timedelta(days=1)).strftime('%Y%m%d')
        start_date = (datetime.date.today() - datetime.timedelta(days=30)).strftime('%Y%m%d')

        # 分批避免超积分限制
        batch = 50
        for i in range(0, len(ts_codes), batch):
            sub = ts_codes[i:i + batch]
            for tc in sub:
                try:
                    df = pro.daily(
                        ts_code=tc,
                        start_date=start_date,
                        end_date=end_date,
                        fields='ts_code,trade_date,vol'
                    )
                    if df is not None and not df.empty:
                        recent = df.sort_values('trade_date', ascending=False).head(BASELINE_DAYS)
                        avg = float(recent['vol'].mean())
                        code6 = tc.split('.')[0]
                        with self._lock:
                            self.vol_baseline[code6] = avg
                except Exception:
                    pass
            time.sleep(0.2)   # tushare 积分保护

        loaded = len(self.vol_baseline)
        print(f'[Combat] tushare baseline 加载完成: {loaded}/{len(ts_codes)} 只')

    def _load_baseline_relay(self, codes_6: list[str]) -> None:
        """降级：用 relay 当日快照的 volume 作为基线（精度较低）"""
        try:
            resp = self._session.post(
                f'{self.relay_url}/api/snapshot/batch',
                json={'codes': codes_6},
                timeout=30
            )
            if resp.status_code == 200:
                snaps = resp.json().get('data', [])
                for s in snaps:
                    code6 = s.get('code', '')
                    vol   = _safe_float(s.get('volume', 0))
                    if code6 and vol > 0:
                        # 降级：把当日当前成交量当作基线（误差大但能用）
                        with self._lock:
                            self.vol_baseline[code6] = vol
                print(f'[Combat] relay baseline 降级加载: {len(snaps)} 只')
        except Exception as e:
            print(f'[Combat] relay baseline 失败: {e}')

    def load_moat(self) -> None:
        """加载护城河配置文件"""
        paths = []
        if self.base_path:
            paths.append(os.path.join(self.base_path, 'output', MOAT_CONFIG_FILE))
            paths.append(os.path.join(self.base_path, MOAT_CONFIG_FILE))
        paths.append(os.path.expanduser(f'~/{MOAT_CONFIG_FILE}'))

        for p in paths:
            if os.path.exists(p):
                try:
                    # 支持 jsonc（含注释）
                    with open(p, encoding='utf-8') as f:
                        text = '\n'.join(
                            line for line in f
                            if not line.strip().startswith('//')
                        )
                    cfg = json.loads(text)
                    with self._lock:
                        self.moat_cfg = cfg
                    print(f'[Combat] moat 配置加载: {p} ({len(cfg)} 只)')
                    return
                except Exception as e:
                    print(f'[Combat] moat 配置读取失败: {p}: {e}')
        print('[Combat] 无 moat 配置文件，护城河功能停用')

    def set_moat(self, code6: str, moat_low: float, moat_high: float) -> None:
        """动态设置单只股票的护城河区间"""
        with self._lock:
            self.moat_cfg[code6] = {'moat_low': moat_low, 'moat_high': moat_high}

    def save_moat_config(self) -> None:
        """持久化当前护城河配置"""
        if not self.base_path:
            return
        path = os.path.join(self.base_path, 'output', MOAT_CONFIG_FILE)
        try:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            tmp = path + '.tmp'
            with open(tmp, 'w', encoding='utf-8') as f:
                json.dump(self.moat_cfg, f, ensure_ascii=False, indent=2)
            os.replace(tmp, path)
        except Exception as e:
            print(f'[Combat] moat 配置保存失败: {e}')

    # ── 快照拉取 ─────────────────────────────────────────

    def fetch_full_snapshot(self, codes: list[str]) -> list[dict]:
        """
        从 relay 拉取完整快照（含 buy_vol / sell_vol）。
        优先 /api/snapshot/full，降级 /api/snapshot/batch。
        snap: /api/snapshot/full
        """
        payload = {'codes': codes}
        for endpoint in ['/api/snapshot/full', '/api/snapshot/batch']:
            try:
                resp = self._session.post(
                    self.relay_url + endpoint,
                    json=payload,
                    timeout=20
                )
                if resp.status_code == 200:
                    data = resp.json().get('data', [])
                    if data:
                        return data
            except Exception as e:
                print(f'[Combat] fetch_full_snapshot {endpoint} 失败: {e}')
        return []

    # ── 核心计算 ─────────────────────────────────────────

    def scan(self, code: str, snap: dict) -> dict:
        """
        计算单只股票的实时战斗指标。

        参数：
          code  : 6位股票代码（如 '600519'）
          snap  : relay 返回的快照 dict，包含：
                  price, pre_close, open, volume, buy_vol, sell_vol,
                  amount, high, low, circ_mv 等字段

        返回 metrics dict，含：
          lds, rvol, vwap, vwap_pos, obi, obi_smooth, combat_score,
          moat_active, moat_status, signals
        """
        price      = _safe_float(snap.get('price'))
        pre_close  = _safe_float(snap.get('pre_close'))
        open_p     = _safe_float(snap.get('open'))
        volume     = _safe_float(snap.get('volume'))    # 当日累计成交量（手）
        buy_vol    = _safe_float(snap.get('buy_vol'))   # 外盘（手）
        sell_vol   = _safe_float(snap.get('sell_vol'))  # 内盘（手）
        amount     = _safe_float(snap.get('amount'))    # 成交额（万元）

        if price <= 0:
            return self._empty_metrics(code)

        # ── LDS（多空驱动强度）──────────────────────────
        total_traded = buy_vol + sell_vol
        if total_traded > 0:
            lds = buy_vol / total_traded * 100.0
        else:
            # 无外内盘数据：用涨跌幅近似
            if pre_close > 0:
                pct = (price - pre_close) / pre_close * 100
                lds = _clamp(50 + pct * 3, 0, 100)
            else:
                lds = 50.0

        # ── RVOL（相对成交量）──────────────────────────
        baseline = self.vol_baseline.get(code, 0)
        if baseline > 0 and volume > 0:
            # 根据当前时间估算全天预期量（防止早盘 RVOL 虚高）
            now     = datetime.datetime.now()
            elapsed = (now.hour * 60 + now.minute) - 9 * 60 - 30
            total_min = 4 * 60  # 9:30-11:30(120) + 13:00-15:00(120)
            elapsed = max(1, min(elapsed, total_min))
            # 午休调整：11:30前按上午，之后按全天
            if now.hour < 13:
                progress = elapsed / total_min
            else:
                morning = 120
                afternoon = (now.hour - 13) * 60 + now.minute
                progress = (morning + afternoon) / total_min
            progress = _clamp(progress, 0.05, 1.0)
            expected_vol = baseline * progress
            rvol = volume / expected_vol
        else:
            rvol = 1.0

        # ── VWAP（成交量加权均价）─────────────────────
        state = self._vwap_state.get(code)
        if state is None:
            # 初始化：用开盘价 × 当前量作为起点
            state = {'cum_pv': open_p * volume, 'cum_v': volume}
            self._vwap_state[code] = state
        else:
            # 增量更新（近似：用当前价格更新）
            # 真实 VWAP 需要每笔成交，这里用快照量增量近似
            state['cum_pv'] = price * volume   # 用累计重算（快照是累计量）
            state['cum_v']  = volume

        vwap = state['cum_pv'] / state['cum_v'] if state['cum_v'] > 0 else price
        vwap_pos = price >= vwap
        vwap_deviation = (price - vwap) / vwap * 100 if vwap > 0 else 0.0

        # ── OBI（订单薄失衡）──────────────────────────
        if total_traded > 0:
            obi = (buy_vol - sell_vol) / total_traded
        else:
            obi = 0.0

        buf = self.obi_buffer[code]
        buf.append(obi)
        # 指数移动平均平滑
        alpha = 2 / (len(buf) + 1)
        obi_smooth = obi
        for v in list(buf)[:-1]:
            obi_smooth = alpha * v + (1 - alpha) * obi_smooth
        obi_smooth = _clamp(obi_smooth, -1.0, 1.0)

        # ── 战斗分 (0-100) ─────────────────────────────
        # 各维度归一化到 [0, 1]
        lds_norm  = _clamp(lds / 100.0, 0, 1)
        rvol_norm = _clamp((rvol - 0.3) / 2.7, 0, 1)   # [0.3, 3.0] → [0,1]
        vwap_norm = _clamp((vwap_deviation + 5) / 10.0, 0, 1)  # [-5%, +5%] → [0,1]
        obi_norm  = _clamp((obi_smooth + 1.0) / 2.0, 0, 1)     # [-1, +1] → [0,1]

        raw_score = (W_LDS * lds_norm + W_RVOL * rvol_norm +
                     W_VWAP * vwap_norm + W_OBI * obi_norm)
        combat_score = int(round(_clamp(raw_score * 100, 0, 100)))

        # ── 信号列表 ──────────────────────────────────
        signals = []
        if lds >= LDS_ATTACK_THRESH:
            signals.append('LDS_ATTACK')
        if lds <= LDS_WEAK_THRESH:
            signals.append('LDS_WEAK')
        if rvol >= RVOL_SURGE_THRESH:
            signals.append('RVOL_SURGE')
        if obi_smooth >= OBI_SHIELD_THRESH:
            signals.append('OBI_SHIELD')
        if obi_smooth <= OBI_HEAVY_THRESH:
            signals.append('OBI_HEAVY')
        if not vwap_pos:
            signals.append('BELOW_VWAP')

        # ── 护城河状态 ─────────────────────────────────
        moat_active = False
        moat_status = 'INACTIVE'
        moat_info   = self.moat_cfg.get(code, {})
        if moat_info:
            moat_low  = _safe_float(moat_info.get('moat_low',  0))
            moat_high = _safe_float(moat_info.get('moat_high', 0))
            if moat_low > 0 and moat_high > 0:
                moat_active = True
                if price >= moat_low:
                    if 'OBI_SHIELD' in signals:
                        moat_status = 'DEFENDING'   # 主力在支撑位护盘
                    else:
                        moat_status = 'HOLDING'     # 价格在支撑位上方
                else:
                    if 'OBI_HEAVY' in signals:
                        moat_status = 'BREACHED'    # 支撑被攻破，主力在出货
                    else:
                        moat_status = 'BELOW'       # 跌穿支撑，尚未确认出货

        metrics = {
            'lds':          round(lds, 2),
            'rvol':         round(rvol, 3),
            'vwap':         round(vwap, 2),
            'vwap_pos':     vwap_pos,
            'vwap_dev':     round(vwap_deviation, 3),
            'obi':          round(obi, 4),
            'obi_smooth':   round(obi_smooth, 4),
            'combat_score': combat_score,
            'moat_active':  moat_active,
            'moat_status':  moat_status,
            'signals':      signals,
            # 原始量数据，便于上层记录
            'buy_vol':      int(buy_vol),
            'sell_vol':     int(sell_vol),
            'volume':       int(volume),
            'price':        round(price, 2),
        }

        with self._lock:
            self.latest_metrics[code] = metrics

        return metrics

    def _empty_metrics(self, code: str) -> dict:
        """价格为0时返回空指标，不影响主流程"""
        return {
            'lds': 50.0, 'rvol': 1.0, 'vwap': 0.0, 'vwap_pos': True,
            'vwap_dev': 0.0, 'obi': 0.0, 'obi_smooth': 0.0,
            'combat_score': 50, 'moat_active': False, 'moat_status': 'INACTIVE',
            'signals': [], 'buy_vol': 0, 'sell_vol': 0, 'volume': 0, 'price': 0.0
        }

    # ── 格式化输出 ────────────────────────────────────────

    def format_for_prompt(self, code: str) -> str:
        """
        生成适合注入 AI prompt 的战斗状态文字。
        格式紧凑，AI 可准确识别。
        """
        m = self.latest_metrics.get(code)
        if not m:
            return ''

        lds_tag  = '🟢多攻' if m['lds'] >= LDS_ATTACK_THRESH else ('🔴空弱' if m['lds'] <= LDS_WEAK_THRESH else '⚪均衡')
        rvol_tag = '🔥放量' if m['rvol'] >= RVOL_SURGE_THRESH else ('📉缩量' if m['rvol'] < 0.5 else '📊正常')
        vwap_tag = '📈>VWAP' if m['vwap_pos'] else '📉<VWAP'
        obi_tag  = '💪护盘' if m['obi_smooth'] >= OBI_SHIELD_THRESH else ('⚠️出货' if m['obi_smooth'] <= OBI_HEAVY_THRESH else '➡️中性')
        moat_str = f" | 护城河:{m['moat_status']}" if m['moat_active'] else ''

        lines = [
            f"【盘中战斗指标】战斗分:{m['combat_score']}分",
            f"  LDS  ({lds_tag}): {m['lds']:.1f}%  外盘{m['buy_vol']:,}手 vs 内盘{m['sell_vol']:,}手",
            f"  RVOL ({rvol_tag}): {m['rvol']:.2f}x  (>2.0=主力进场)",
            f"  VWAP ({vwap_tag}): {m['vwap']:.2f}  偏离{m['vwap_dev']:+.2f}%",
            f"  OBI  ({obi_tag}): {m['obi_smooth']:+.3f}  (>0.3护盘 <-0.3出货){moat_str}",
        ]
        if m['signals']:
            lines.append(f"  ⚡ 信号: {' | '.join(m['signals'])}")

        return '\n'.join(lines)

    def format_for_push(self, code: str) -> str:
        """
        生成适合微信推送的紧凑战斗状态。
        """
        m = self.latest_metrics.get(code)
        if not m:
            return ''
        score = m['combat_score']
        tag   = '🟢强' if score >= 75 else ('🔴弱' if score <= 40 else '🟡中')
        return (f"{tag}战斗分:{score} | "
                f"LDS:{m['lds']:.0f}% OBI:{m['obi_smooth']:+.2f} "
                f"RVOL:{m['rvol']:.1f}x {'📈>VWAP' if m['vwap_pos'] else '📉<VWAP'}")

    def get_all_combat_context(self) -> str:
        """汇总所有持仓股的战斗状态，供 AI 全局感知"""
        if not self.latest_metrics:
            return ''
        lines = ['【全持仓战斗概览】']
        for code, m in self.latest_metrics.items():
            tag = '🟢' if m['combat_score'] >= 75 else ('🔴' if m['combat_score'] <= 40 else '🟡')
            lines.append(
                f"  {tag}{code}: {m['combat_score']}分 "
                f"L{m['lds']:.0f}% R{m['rvol']:.1f}x O{m['obi_smooth']:+.2f}"
                + (f" [{m['moat_status']}]" if m['moat_active'] else '')
            )
        return '\n'.join(lines)

    def generate_sniper_prompt(self, code: str,
                                stock_name: str = '',
                                position: dict = None) -> str:
        """
        生成狙击手决策 prompt 片段，嵌入 AI 主 prompt。
        格式：LDS: {lds}% | RVOL: {rvol}x | VWAP: {vwap} | OBI: {obi}
        """
        m = self.latest_metrics.get(code)
        if not m:
            return f'LDS: ?% | RVOL: ?x | VWAP: ? | OBI: ?'

        base = (f"LDS: {m['lds']:.1f}% | "
                f"RVOL: {m['rvol']:.2f}x | "
                f"VWAP: {m['vwap']:.2f} | "
                f"OBI: {m['obi_smooth']:+.3f}")

        condition = ''
        if m['combat_score'] >= 75:
            condition = '\n- 当前战斗指标强势（战斗分≥75）: LDS > 65%, RVOL > 2.0, OBI > 0.5'
        elif m['combat_score'] <= 40:
            condition = '\n- ⚠️ 当前战斗指标弱势（战斗分≤40）: LDS < 50%'

        if position:
            bp  = _safe_float(position.get('buy_price'))
            sl  = _safe_float(position.get('stop_loss'))
            tgt = _safe_float(position.get('target'))
            price = m['price']
            if bp > 0:
                pnl = (price - bp) / bp * 100
                condition += f'\n- 持仓盈亏: {pnl:+.2f}% (买入{bp:.2f} 止损{sl:.2f} 目标{tgt:.2f})'

        return base + condition

    def generate_all_sniper_prompts(self) -> str:
        """所有持仓的 sniper prompt 汇总"""
        if not self.latest_metrics:
            return ''
        lines = []
        for code, m in self.latest_metrics.items():
            lines.append(f'{code}: ' + self.generate_sniper_prompt(code))
        return '\n'.join(lines)
