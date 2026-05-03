#!/usr/bin/env python3
"""
YOGA V21 — HUD 系统监控面板 (P6: 可视化)
9维度实时面板：终端TUI版本
"""
import os, sys, json, time
from datetime import datetime

BASE_PATH = os.environ.get('YOGA_BASE_PATH',
    os.path.expanduser('~/Documents/YOGA_SYSTEM/jaeger_base'))
TRACK = os.path.join(BASE_PATH, 'track')

# ANSI颜色
C = {
    'R': '\033[91m', 'G': '\033[92m', 'Y': '\033[93m',
    'B': '\033[94m', 'M': '\033[95m', 'C': '\033[96m',
    'W': '\033[97m', 'DIM': '\033[2m', '0': '\033[0m',
    'BG': '\033[100m', 'BOLD': '\033[1m',
}

def _read(path, default=None):
    try:
        with open(path, 'r', encoding='utf-8') as f:
            return json.load(f)
    except: return default

def _age(path):
    """文件年龄(小时)"""
    try: return (time.time() - os.path.getmtime(path)) / 3600
    except: return 999

def _bar(pct, width=20, filled='█', empty='░'):
    n = int(pct * width)
    return filled * n + empty * (width - n)

class YogaHUD:
    def render(self) -> str:
        lines = []
        now = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
        lines.append(f"{C['BOLD']}{C['C']}╔══════════════════════════════════════════════╗{C['0']}")
        lines.append(f"{C['BOLD']}{C['C']}║  🏛️  YOGA V21 Hermes HUD  {now}  ║{C['0']}")
        lines.append(f"{C['BOLD']}{C['C']}╚══════════════════════════════════════════════╝{C['0']}")

        lines.append(self._panel_regime())
        lines.append(self._panel_positions())
        lines.append(self._panel_camel())
        lines.append(self._panel_memory())
        lines.append(self._panel_incident())
        lines.append(self._panel_data_freshness())
        lines.append(self._panel_strategies())
        return '\n'.join(lines)

    def _panel_regime(self):
        regime = _read(os.path.join(TRACK, 'market_regime.json'), {})
        score = regime.get('score', '?')
        rtype = regime.get('regime_type', '?')
        if isinstance(score, (int,float)):
            color = C['G'] if score >= 65 else (C['R'] if score < 45 else C['Y'])
            bar = _bar(score / 100)
        else:
            color, bar = C['DIM'], _bar(0)
        return (f"\n{C['BOLD']}📊 市场环境{C['0']}\n"
                f"  Regime: {color}{rtype} ({score}分){C['0']}  {bar}\n"
                f"  情绪阶段: {regime.get('emotion_phase', '?')}")

    def _panel_positions(self):
        pos = _read(os.path.join(TRACK, 'positions.json'), {})
        items = pos.get('positions', []) if isinstance(pos, dict) else (pos if isinstance(pos, list) else [])
        if not items:
            return f"\n{C['BOLD']}💼 持仓{C['0']}\n  {C['DIM']}空仓{C['0']}"
        lines = [f"\n{C['BOLD']}💼 持仓 ({len(items)}只){C['0']}"]
        for p in items[:5]:
            name = p.get('name', '?')
            pnl = p.get('pnl_pct', 0)
            color = C['G'] if pnl >= 0 else C['R']
            lines.append(f"  {name}: {color}{pnl:+.1f}%{C['0']}")
        return '\n'.join(lines)

    def _panel_camel(self):
        try:
            sys.path.insert(0, BASE_PATH)
            from camel_guard import get_guard
            g = get_guard()
            s = g.get_session_stats()
            return (f"\n{C['BOLD']}🛡️ CaMeL Guard{C['0']}\n"
                    f"  验证: {s['total_checks']}  拦截: {C['R']}{s['blocked']}{C['0']}  "
                    f"警告: {C['Y']}{s['warnings']}{C['0']}  放行: {C['G']}{s['allowed']}{C['0']}")
        except:
            return f"\n{C['BOLD']}🛡️ CaMeL Guard{C['0']}\n  {C['DIM']}未加载{C['0']}"

    def _panel_memory(self):
        mem_path = os.path.expanduser("~/.hermes/MEMORY.md")
        if not os.path.exists(mem_path):
            return f"\n{C['BOLD']}📝 记忆容量{C['0']}\n  {C['DIM']}MEMORY.md 不存在{C['0']}"
        try:
            chars = len(open(mem_path, encoding='utf-8').read())
            pct = chars / 2200
            color = C['G'] if pct < 0.8 else (C['R'] if pct >= 1.0 else C['Y'])
            bar = _bar(min(pct, 1.0))
            return (f"\n{C['BOLD']}📝 记忆容量{C['0']}\n"
                    f"  {color}{chars}/2200 字符 ({pct:.0%}){C['0']}  {bar}")
        except:
            return f"\n{C['BOLD']}📝 记忆容量{C['0']}\n  {C['DIM']}读取失败{C['0']}"

    def _panel_incident(self):
        log = os.path.join(BASE_PATH, 'logs', 'incident_commander.log')
        if not os.path.exists(log):
            return f"\n{C['BOLD']}🏥 自愈引擎{C['0']}\n  {C['G']}无故障记录{C['0']}"
        try:
            with open(log, 'r') as f:
                last_lines = f.readlines()[-3:]
            lines = [f"\n{C['BOLD']}🏥 自愈引擎{C['0']}"]
            for l in last_lines:
                l = l.strip()
                if '拦截' in l or '告警' in l or 'CRITICAL' in l:
                    lines.append(f"  {C['R']}{l[-80:]}{C['0']}")
                else:
                    lines.append(f"  {C['DIM']}{l[-80:]}{C['0']}")
            return '\n'.join(lines)
        except:
            return f"\n{C['BOLD']}🏥 自愈引擎{C['0']}\n  {C['DIM']}日志读取失败{C['0']}"

    def _panel_data_freshness(self):
        checks = {
            'market_regime.json': 28,
            'sector_filter.json': 28,
            'yoga_state.json': 6,
        }
        lines = [f"\n{C['BOLD']}📡 数据新鲜度{C['0']}"]
        for fname, max_h in checks.items():
            fpath = os.path.join(TRACK, fname)
            age = _age(fpath)
            if age > 900:
                lines.append(f"  {fname}: {C['R']}不存在{C['0']}")
            elif age > max_h:
                lines.append(f"  {fname}: {C['R']}{age:.0f}h (过期>{max_h}h){C['0']}")
            else:
                lines.append(f"  {fname}: {C['G']}{age:.1f}h{C['0']}")
        return '\n'.join(lines)

    def _panel_strategies(self):
        strat_dir = os.path.join(os.path.dirname(BASE_PATH), 'strategies')
        if not os.path.exists(strat_dir):
            return f"\n{C['BOLD']}📋 策略目录{C['0']}\n  {C['DIM']}未创建{C['0']}"
        strats = [d for d in os.listdir(strat_dir)
                  if os.path.isdir(os.path.join(strat_dir, d)) and not d.startswith('.')]
        lines = [f"\n{C['BOLD']}📋 策略目录 ({len(strats)}){C['0']}"]
        for s in strats:
            agent_file = os.path.join(strat_dir, s, 'AGENTS.md')
            if os.path.exists(agent_file):
                age = _age(agent_file)
                lines.append(f"  {C['G']}✓{C['0']} {s} ({age:.0f}h ago)")
            else:
                lines.append(f"  {C['DIM']}○ {s} (无AGENTS.md){C['0']}")
        return '\n'.join(lines)


if __name__ == '__main__':
    hud = YogaHUD()
    if len(sys.argv) > 1 and sys.argv[1] == '--watch':
        while True:
            os.system('clear')
            print(hud.render())
            time.sleep(10)
    else:
        print(hud.render())
