#!/usr/bin/env python3
"""
patch_sentinel_v82.py
══════════════════════════════════════════════════════════════
将 jaeger_sentinel_v82.py 的三个引擎注入 jaeger_sentinel.py

注入位置：
  P1 — 文件头部：import init_v82_engines
  P2 — __init__：初始化三个引擎
  P3 — run() 主循环开始处：盘前竞价 + regime滤网
  P4 — 持仓处理块：trailing stop check
  P5 — 持仓处理块：regime 对增强告警做过滤
══════════════════════════════════════════════════════════════
"""

import re, shutil, sys, os

TARGET = '/Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base/jaeger_sentinel.py'
BACKUP = TARGET + '.bak_before_v82'


# ── 补丁块 ────────────────────────────────────────────────

P1_IMPORT = '''
# ── V8.2 三项增强模块 ─────────────────────────────────────
try:
    from jaeger_sentinel_v82 import init_v82_engines, RegimeFilter
    _V82_LOADED = True
except ImportError:
    _V82_LOADED = False
    def init_v82_engines(*a, **k):
        class _Dummy:
            def check(self, *a, **k): return []
            def run(self, *a, **k): pass
            def get_params(self, *a): return {'stop_mult':1.0,'fund_mult':1.0,'warn_holding':False,'emergency':False,'regime_type':'UNKNOWN','regime_score':50,'env_desc':''}
            def load_regime(self): return {}
            def check_and_warn(self, *a, **k): pass
            def apply_to_alert(self, a, p): return a
            def on_new_position(self, *a): pass
        d = _Dummy()
        return d, d, d
    class RegimeFilter:
        pass
'''

P2_INIT = '''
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
'''

P3_LOOP_HEAD = '''
            # ── V8.2 盘前竞价预判 ────────────────────────────
            try:
                _regime_data = self.regime_filter.load_regime()
                self.premarket.run(positions, watch_list, _regime_data)
            except Exception as _pe:
                pass

            # ── V8.2 市场环境滤网：每轮刷新 regime 参数 ───────
            try:
                _regime_data = self.regime_filter.load_regime()
                self._regime_params = self.regime_filter.get_params(_regime_data)
                # 熊市/恐慌市主动推送持仓风险警告（每天一次）
                self.regime_filter.check_and_warn(_regime_data, positions)
            except Exception as _re:
                self._regime_params = {}

'''

P4_TRAILING = '''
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

'''

P5_REGIME_FILTER = '''
                    # ── V8.2 regime滤网：过滤增强告警 ────────────
                    if self._regime_params:
                        _filtered = []
                        for _ea in enhanced_alerts:
                            _r = self.regime_filter.apply_to_alert(
                                _ea, self._regime_params
                            )
                            if _r is not None:
                                _filtered.append(_r)
                        enhanced_alerts = _filtered

'''


# ── 应用补丁 ──────────────────────────────────────────────

def apply():
    if not os.path.exists(TARGET):
        print(f'[ERROR] 找不到 {TARGET}')
        sys.exit(1)

    shutil.copy2(TARGET, BACKUP)
    print(f'[OK] 备份 → {BACKUP}')

    with open(TARGET, 'r', encoding='utf-8') as f:
        src = f.read()

    original = src

    # P1: import（插到 from jaeger_sentinel_alerts import 块之后）
    if 'from jaeger_sentinel_v82' not in src:
        src = src.replace(
            '# -- 增强告警模块\n',
            '# -- 增强告警模块\n' + P1_IMPORT,
            1
        )
        if 'from jaeger_sentinel_v82' not in src:
            # 备用锚点：插到文件第3行
            lines = src.split('\n')
            lines.insert(3, P1_IMPORT)
            src = '\n'.join(lines)
        print('[OK] P1: import 已插入')
    else:
        print('[SKIP] P1: 已存在')

    # P2: __init__ 引擎初始化（插到 alert_hist 初始化之后）
    if '_V82_LOADED' not in src or 'self.trailing' not in src:
        src = src.replace(
            '        # ── 增强告警历史缓存 ────────────────────────────\n'
            '        self.alert_hist = AlertHistoryCache()\n',
            '        # ── 增强告警历史缓存 ────────────────────────────\n'
            '        self.alert_hist = AlertHistoryCache()\n' + P2_INIT,
            1
        )
        print('[OK] P2: __init__ 引擎初始化已插入')
    else:
        print('[SKIP] P2: 已存在')

    # P3: 主循环头部（在 "持仓重载" 块之前插入）
    LOOP_ANCHOR = '            # ── 持仓重载（文件修改时）──'
    if 'V8.2 盘前竞价预判' not in src:
        src = src.replace(
            LOOP_ANCHOR,
            P3_LOOP_HEAD + LOOP_ANCHOR,
            1
        )
        print('[OK] P3: 主循环盘前+regime已插入')
    else:
        print('[SKIP] P3: 已存在')

    # P4: trailing stop（插到持仓块里 "增强告警检查（持仓）" 之前）
    POS_ANCHOR = '                    # ── 增强告警检查（持仓）─────────────────────'
    if 'V8.2 动态止盈跟踪' not in src:
        src = src.replace(
            POS_ANCHOR,
            P4_TRAILING + POS_ANCHOR,
            1
        )
        print('[OK] P4: trailing stop已插入')
    else:
        print('[SKIP] P4: 已存在')

    # P5: regime过滤（插到增强告警列表生成后、推送前）
    FILTER_ANCHOR = '                    for ea in enhanced_alerts:'
    if 'V8.2 regime滤网' not in src:
        src = src.replace(
            FILTER_ANCHOR,
            P5_REGIME_FILTER + FILTER_ANCHOR,
            1
        )
        print('[OK] P5: regime过滤已插入')
    else:
        print('[SKIP] P5: 已存在')

    if src == original:
        print('\n[WARN] 没有任何修改，请检查锚点是否匹配当前版本')
        sys.exit(1)

    with open(TARGET, 'w', encoding='utf-8') as f:
        f.write(src)

    print(f'\n✅ 所有补丁写入完成 → {TARGET}')
    print('验证：python3 -c "import jaeger_sentinel; print(\'OK\')"')


if __name__ == '__main__':
    apply()
