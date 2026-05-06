"""
jaeger_datasource_doctor.py — 数据源健康医生 v1.0
============================================================
功能：
  1. 检查 relay_server 所有 API 端点响应
  2. 验证外部数据源可用性（腾讯行情、AKShare）
  3. 检查 AI 模型 Key 有效性（Qwen / DeepSeek）
  4. 检查关键配置项完整性（SCT、Tushare等）
  5. 检查关键数据文件存活和新鲜度
  6. 生成诊断报告，支持企微推送

运行方式：
  python3 jaeger_datasource_doctor.py            # 快速检查 + 打印
  python3 jaeger_datasource_doctor.py --push     # 检查 + 推送摘要到企微
  python3 jaeger_datasource_doctor.py --fix      # 检查 + 自动尝试重启 relay_server
  python3 jaeger_datasource_doctor.py --json     # 输出 JSON 格式便于接入监控
============================================================
"""

import os
import sys
import json
import time
import datetime
import argparse
import subprocess
import traceback

try:
    import requests
except ImportError:
    print("❌ requests 未安装，请运行: pip install requests")
    sys.exit(1)

# ──────────────────────────────────────────────
# 从 jaeger_core 导入配置
# ──────────────────────────────────────────────
try:
    from jaeger_core import (
        BASE_PATH, TRACK_PATH, LOG_DIR,
        RELAY_URL, RELAY_SECRET,
        SCT_KEY, QWEN_KEY, DEEPSEEK_KEY, TUSHARE_TOKEN,
        QWEN_URL, DEEPSEEK_URL,
        get_today_str, push_wechat,
    )
    _CORE_OK = True
except ImportError:
    _CORE_OK = False
    BASE_PATH    = '/root/jaeger_base'
    TRACK_PATH   = os.path.join(BASE_PATH, 'track')
    LOG_DIR      = os.path.join(BASE_PATH, 'logs')
    RELAY_URL    = 'http://127.0.0.1:5088'
    RELAY_SECRET = ''
    SCT_KEY      = ''
    QWEN_KEY     = ''
    DEEPSEEK_KEY = ''
    TUSHARE_TOKEN= ''
    QWEN_URL     = 'https://dashscope.aliyuncs.com/compatible-mode/v1/chat/completions'
    DEEPSEEK_URL = 'https://api.deepseek.com/chat/completions'
    def get_today_str(): return datetime.datetime.now().strftime('%Y%m%d')
    def push_wechat(title, body, **kw):
        if not SCT_KEY: return
        requests.post(f'https://sctapi.ftqq.com/{SCT_KEY}.send',
                      data={'title': title, 'desp': body}, timeout=10)

REPORT_PATH = os.path.join(LOG_DIR, f'datasource_report_{get_today_str()}.json')
JSON_ONLY = False

# ──────────────────────────────────────────────
# 颜色输出（终端）
# ──────────────────────────────────────────────
def _c(text, color):
    codes = {'green': '\033[92m', 'red': '\033[91m', 'yellow': '\033[93m',
             'cyan': '\033[96m', 'bold': '\033[1m', 'reset': '\033[0m'}
    return f"{codes.get(color,'')}{text}{codes['reset']}"

def _emit(msg):
    if not JSON_ONLY:
        print(msg)

def ok(msg):  _emit(f"  {_c('✅ OK', 'green')}  {msg}")
def fail(msg):_emit(f"  {_c('❌ FAIL', 'red')}  {msg}")
def warn(msg):_emit(f"  {_c('⚠️  WARN', 'yellow')} {msg}")
def info(msg):_emit(f"  {_c('ℹ️  INFO', 'cyan')} {msg}")

# ──────────────────────────────────────────────
# 通用 HTTP 工具
# ──────────────────────────────────────────────
RELAY_HDR = {'X-Auth-Token': RELAY_SECRET, 'Content-Type': 'application/json'}

def _get(url, params=None, timeout=8, headers=None):
    return requests.get(url, headers=headers or RELAY_HDR, params=params, timeout=timeout)

def _post(url, payload=None, timeout=8, headers=None):
    return requests.post(url, headers=headers or RELAY_HDR, json=payload or {}, timeout=timeout)

def relay(path):
    return RELAY_URL.rstrip('/') + path


def _relay_process_snapshot():
    """Inspect relay availability without mutating process state."""
    try:
        result = subprocess.run(
            ['pgrep', '-f', 'relay_server.py'],
            capture_output=True, text=True, timeout=5
        )
        server_pids = [pid for pid in result.stdout.strip().split() if pid]

        tunnel = subprocess.run(
            ['pgrep', '-f', r'/usr/bin/ssh -N .* -L 5088:127.0.0.1:5088'],
            capture_output=True, text=True, timeout=5
        )
        tunnel_pids = [pid for pid in tunnel.stdout.strip().split() if pid]
    except Exception as exc:
        return {
            'relay_server_running': False,
            'relay_tunnel_running': False,
            'relay_server_pids': [],
            'relay_tunnel_pids': [],
            'inspect_error': str(exc),
        }

    return {
        'relay_server_running': bool(server_pids),
        'relay_tunnel_running': bool(tunnel_pids),
        'relay_server_pids': server_pids,
        'relay_tunnel_pids': tunnel_pids,
    }


def _describe_connection_failure(target_kind, name):
    if target_kind == 'relay':
        snapshot = _relay_process_snapshot()
        if snapshot.get('inspect_error'):
            return f"relay 连通性检查失败（无法确认进程状态）: {snapshot['inspect_error']}"
        if snapshot['relay_server_running'] or snapshot['relay_tunnel_running']:
            return f"relay URL 不可达或监听异常: {RELAY_URL}"
        return f"relay 本地未启动: relay_url={RELAY_URL}"
    if target_kind == 'external':
        return f"外网请求失败（连接建立失败）: {name}"
    if target_kind == 'ai':
        return f"AI 接口连接失败（网络/代理异常）: {name}"
    return f"连接失败: {name}"


def _describe_timeout_failure(target_kind, name, elapsed_ms):
    if target_kind == 'relay':
        return f"relay 请求超时（>{elapsed_ms}ms）: {name}"
    if target_kind == 'external':
        return f"外网请求超时（>{elapsed_ms}ms）: {name}"
    if target_kind == 'ai':
        return f"AI 接口请求超时（>{elapsed_ms}ms）: {name}"
    return f"请求超时（>{elapsed_ms}ms）: {name}"

# ══════════════════════════════════════════════
# 检查项定义
# ══════════════════════════════════════════════

class CheckResult:
    def __init__(self, name, status, detail='', latency_ms=None):
        self.name       = name
        self.status     = status   # OK / FAIL / WARN / SKIP
        self.detail     = detail
        self.latency_ms = latency_ms
        self.ts         = datetime.datetime.now().isoformat()

    def to_dict(self):
        return {'name': self.name, 'status': self.status,
                'detail': self.detail, 'latency_ms': self.latency_ms, 'ts': self.ts}


Results: list[CheckResult] = []

def check(name, fn, target_kind='generic') -> CheckResult:
    """执行单项检查，捕获所有异常"""
    t0 = time.time()
    try:
        status, detail = fn()
        ms = int((time.time() - t0) * 1000)
        r = CheckResult(name, status, detail, ms)
    except requests.exceptions.ConnectionError:
        r = CheckResult(name, 'FAIL', _describe_connection_failure(target_kind, name))
    except requests.exceptions.Timeout:
        elapsed_ms = int((time.time() - t0) * 1000)
        r = CheckResult(name, 'FAIL', _describe_timeout_failure(target_kind, name, elapsed_ms))
    except requests.exceptions.RequestException as e:
        r = CheckResult(name, 'FAIL', f'HTTP请求异常: {type(e).__name__}: {e}')
    except Exception as e:
        r = CheckResult(name, 'FAIL', f'{type(e).__name__}: {e}')
    Results.append(r)
    return r


# ══════════════════════════════════════════════
# 一、relay_server 核心端点检查
# ══════════════════════════════════════════════

def _section(title):
    _emit(f"\n{_c('▶ ' + title, 'bold')}")

def check_relay_all():
    _section("relay_server 端点检查")

    # 1. 健康检查
    def _health():
        r = _get(relay('/health'), timeout=5)
        if r.status_code == 200:
            d = r.json()
            return 'OK', f"status={d.get('status')} time={d.get('time','')[:19]}"
        return 'FAIL', f'HTTP {r.status_code}'
    cr = check('relay /health', _health, target_kind='relay')
    _print_result(cr)

    # relay 挂了后面全跳过
    if cr.status != 'OK':
        fail("relay_server 不可达，跳过所有 API 端点检查")
        return False

    # 2. 行情快照（用持仓第一只）
    def _snapshot():
        pos_file = os.path.join(TRACK_PATH, 'positions.json')
        try:
            data = json.load(open(pos_file, encoding='utf-8'))
            codes = [p['ts_code'].split('.')[0]
                     for p in (data.get('positions', []) + data.get('watch_list', []))[:3]
                     if p.get('ts_code')]
        except Exception:
            codes = ['000001']
        if not codes:
            codes = ['000001']
        r = _post(relay('/api/snapshot/batch'), {'codes': codes}, timeout=10)
        if r.status_code == 200:
            d = r.json()
            cnt = len(d.get('data', []))
            return ('OK' if cnt > 0 else 'WARN'), f"返回 {cnt}/{len(codes)} 条"
        return 'FAIL', f'HTTP {r.status_code}'
    _print_result(check('relay /api/snapshot/batch', _snapshot, target_kind='relay'))

    # 3. 板块资金流向
    def _block_flow():
        r = _get(relay('/api/akshare/block_flow'), params={'sector': 'industry'}, timeout=15)
        if r.status_code == 200:
            d = r.json()
            rows = d.get('data', [])
            top = [str(x.get('行业') or x.get('plate_name', '?')) for x in rows[:3]]
            return 'OK', f"共{len(rows)}条 TOP3={top}"
        return 'FAIL', f'HTTP {r.status_code}'
    _print_result(check('relay /api/akshare/block_flow', _block_flow, target_kind='relay'))

    # 4. 北向资金
    def _northbound():
        r = _get(relay('/api/akshare/northbound'), params={'days': 3}, timeout=15)
        if r.status_code == 200:
            d = r.json()
            rows = d.get('data', [])
            return 'OK', f"返回 {len(rows)} 条"
        return 'FAIL', f'HTTP {r.status_code}'
    _print_result(check('relay /api/akshare/northbound', _northbound, target_kind='relay'))

    # 5. 龙虎榜
    def _dragon_tiger():
        r = _get(relay('/api/akshare/dragon_tiger'), timeout=15)
        if r.status_code == 200:
            d = r.json()
            return 'OK', f"ok={d.get('ok')} count={d.get('count', len(d.get('data', [])))}"
        return 'FAIL', f'HTTP {r.status_code}'
    _print_result(check('relay /api/akshare/dragon_tiger', _dragon_tiger, target_kind='relay'))

    # 6. 解禁日历
    def _unlock():
        r = _get(relay('/api/akshare/unlock_schedule'), timeout=15)
        if r.status_code == 200:
            d = r.json()
            return 'OK', f"ok={d.get('ok')}"
        return 'FAIL', f'HTTP {r.status_code}'
    _print_result(check('relay /api/akshare/unlock_schedule', _unlock, target_kind='relay'))

    # 7. 资金流向批量
    def _fundflow():
        r = _post(relay('/api/fundflow/batch'), {'codes': ['000001', '600519']}, timeout=12)
        if r.status_code in (200, 204):
            return 'OK', f'HTTP {r.status_code}'
        return 'WARN', f'HTTP {r.status_code}（部分接口可能受市场时间影响）'
    _print_result(check('relay /api/fundflow/batch', _fundflow, target_kind='relay'))

    return True


# ══════════════════════════════════════════════
# 二、外部数据源直连检查（绕过 relay）
# ══════════════════════════════════════════════

def check_external():
    _section("外部数据源直连检查")

    # 腾讯行情
    def _tencent():
        url = 'http://qt.gtimg.cn/q=sh000001'
        r = requests.get(url, timeout=8, headers={'User-Agent': 'Mozilla/5.0'})
        if r.status_code == 200 and 'v_sh000001' in r.text:
            price_part = r.text.split('~')[3] if '~' in r.text else '?'
            return 'OK', f'上证指数={price_part}'
        return 'FAIL', f'HTTP {r.status_code} / 响应异常'
    _print_result(check('腾讯行情 qt.gtimg.cn', _tencent, target_kind='external'))

    # 财联社快讯（简单 HEAD 检测）
    def _cls():
        r = requests.get(
            'https://www.cls.cn/telegraph',
            headers={'User-Agent': 'Mozilla/5.0'}, timeout=8
        )
        return ('OK' if r.status_code == 200 else 'WARN'), f'HTTP {r.status_code}'
    _print_result(check('财联社 cls.cn 可达性', _cls, target_kind='external'))

    # AKShare 可用性（通过 relay 间接验证，已在上方测试）
    info("AKShare 可用性已通过 relay 端点间接验证")


# ══════════════════════════════════════════════
# 三、AI 模型 Key 有效性检查
# ══════════════════════════════════════════════

def check_ai_keys():
    _section("AI 模型 Key 验证")

    # 千问
    def _qwen():
        if not QWEN_KEY:
            return 'FAIL', 'QWEN_KEY 未配置'
        r = requests.post(
            QWEN_URL,
            headers={'Authorization': f'Bearer {QWEN_KEY}', 'Content-Type': 'application/json'},
            json={'model': 'qwen-max',
                  'messages': [{'role': 'user', 'content': '回复数字1'}],
                  'max_tokens': 5},
            timeout=20,
        )
        if r.status_code == 200:
            return 'OK', f'响应正常 model=qwen-max'
        elif r.status_code == 401:
            return 'FAIL', 'Key 无效（401 Unauthorized）'
        elif r.status_code == 429:
            return 'WARN', '触发限速（429），Key 本身有效'
        return 'WARN', f'HTTP {r.status_code}: {r.text[:60]}'
    _print_result(check('Qwen (qwen-max)', _qwen, target_kind='ai'))

    # DeepSeek
    def _deepseek():
        if not DEEPSEEK_KEY:
            return 'FAIL', 'DEEPSEEK_KEY 未配置'
        r = requests.post(
            DEEPSEEK_URL,
            headers={'Authorization': f'Bearer {DEEPSEEK_KEY}', 'Content-Type': 'application/json'},
            json={'model': 'deepseek-chat',
                  'messages': [{'role': 'user', 'content': '回复数字1'}],
                  'max_tokens': 5},
            timeout=25,
        )
        if r.status_code == 200:
            return 'OK', '响应正常 model=deepseek-chat'
        elif r.status_code == 401:
            return 'FAIL', 'Key 无效（401）'
        elif r.status_code == 429:
            return 'WARN', '触发限速（429），Key 有效'
        return 'WARN', f'HTTP {r.status_code}: {r.text[:60]}'
    _print_result(check('DeepSeek (deepseek-chat)', _deepseek, target_kind='ai'))

    # SCT 推送 Key
    def _sct():
        if not SCT_KEY:
            return 'WARN', 'SCT_KEY 未配置（将无法推送企微）'
        # 仅检查格式，不发送实际消息
        if len(SCT_KEY) > 10 and SCT_KEY.startswith('SCT'):
            return 'OK', f'Key 格式正常 前缀=SCT...'
        return 'WARN', 'Key 格式异常，请核查'
    _print_result(check('ServerChan SCT_KEY', _sct))

    # Tushare Token
    def _tushare():
        if not TUSHARE_TOKEN:
            return 'WARN', 'TUSHARE_TOKEN 未配置'
        return 'OK', f'Token 已配置（长度={len(TUSHARE_TOKEN)}）'
    _print_result(check('Tushare Token', _tushare))


# ══════════════════════════════════════════════
# 四、关键文件存活 & 新鲜度检查
# ══════════════════════════════════════════════

def check_files():
    _section("关键数据文件检查")

    today = get_today_str()

    # 文件列表：(显示名, 路径, 最大允许age分钟, 必须存在)
    FILES = [
        ('positions.json',        os.path.join(TRACK_PATH, 'positions.json'),       None,  True),
        ('market_regime.json',    os.path.join(TRACK_PATH, 'market_regime.json'),    720,   False),
        ('confluence_today.json', os.path.join(TRACK_PATH, 'confluence_today.json'), 720,   False),
        ('sector_filter.json',    os.path.join(TRACK_PATH, 'sector_filter.json'),    1440,  False),
        (f'news_brief_{today}',   os.path.join(TRACK_PATH, f'news_brief_{today}.json'), 720, False),
        (f'pick_{today}',         os.path.join(TRACK_PATH, f'pick_{today}.json'),    720,   False),
        ('basic_cache.csv',       os.path.join(BASE_PATH, 'basic_cache.csv'),        1440,  False),
        ('position_plan.json',    os.path.join(TRACK_PATH, 'position_plan.json'),    1440,  False),
    ]

    for display, path, max_age_min, required in FILES:
        def _file_check(p=path, age=max_age_min, req=required, disp=display):
            if not os.path.exists(p):
                return ('FAIL' if req else 'WARN'), f'文件不存在: {os.path.basename(p)}'
            size = os.path.getsize(p)
            mtime = os.path.getmtime(p)
            age_min = (time.time() - mtime) / 60
            detail = f'大小={size}B 距上次更新={age_min:.0f}min'
            if size < 10:
                return 'WARN', f'文件过小（可能为空）: {detail}'
            if age and age_min > age:
                return 'WARN', f'文件过期（>{age}min）: {detail}'
            return 'OK', detail

        _print_result(check(f'文件 {display}', _file_check))

    # 日志目录磁盘空间
    def _disk():
        stat = os.statvfs(BASE_PATH)
        free_gb = stat.f_frsize * stat.f_bavail / 1024**3
        total_gb = stat.f_frsize * stat.f_blocks / 1024**3
        used_pct = (1 - stat.f_bavail / stat.f_blocks) * 100 if stat.f_blocks else 0
        if used_pct > 90:
            return 'FAIL', f'磁盘使用率 {used_pct:.0f}%，剩余 {free_gb:.1f}GB'
        if used_pct > 75:
            return 'WARN', f'磁盘使用率 {used_pct:.0f}%，剩余 {free_gb:.1f}GB'
        return 'OK', f'使用率 {used_pct:.0f}% 剩余 {free_gb:.1f}GB / 总计 {total_gb:.1f}GB'
    _print_result(check('磁盘空间', _disk))


# ══════════════════════════════════════════════
# 五、relay_server 进程检查（是否在运行）
# ══════════════════════════════════════════════

def check_process():
    _section("系统进程检查")

    def _relay_process():
        try:
            snapshot = _relay_process_snapshot()
            if snapshot.get('inspect_error'):
                return 'WARN', f"进程检查失败: {snapshot['inspect_error']}"
            if snapshot['relay_server_running']:
                return 'OK', f"relay_server.py PID={', '.join(snapshot['relay_server_pids'])}"
            if snapshot['relay_tunnel_running']:
                return 'OK', f"relay-tunnel PID={', '.join(snapshot['relay_tunnel_pids'])}"
            return 'FAIL', f'relay 本地未启动（relay_url={RELAY_URL}）'
        except Exception as e:
            return 'WARN', f'进程检查失败: {e}'
    _print_result(check('relay 通道进程', _relay_process))

    def _python_version():
        import sys
        ver = sys.version.split()[0]
        major, minor = int(ver.split('.')[0]), int(ver.split('.')[1])
        if major < 3 or (major == 3 and minor < 10):
            return 'WARN', f'Python {ver}（建议 3.10+）'
        return 'OK', f'Python {ver}'
    _print_result(check('Python 版本', _python_version))


# ══════════════════════════════════════════════
# 自动修复：尝试重启 relay_server
# ══════════════════════════════════════════════

def try_fix_relay():
    _emit(f"\n{_c('🔧 尝试自动修复 relay_server...', 'yellow')}")
    # 优先拉起 relay-tunnel（与当前 launchd 架构一致）；失败再回退本地 relay_server
    uid = os.getuid()
    try:
        subprocess.run(
            ['launchctl', 'kickstart', '-k', f'gui/{uid}/com.yoga.relay-tunnel'],
            capture_output=True, text=True, timeout=8
        )
        time.sleep(2)
        r = requests.get(relay('/health'), timeout=5)
        if r.status_code == 200:
            ok("relay-tunnel 已恢复，relay /health 可达")
            return True
    except Exception:
        pass

    start_cmd = f'cd {BASE_PATH} && nohup python3 relay_server.py > {LOG_DIR}/relay_server.log 2>&1 &'
    try:
        subprocess.run(start_cmd, shell=True, timeout=5)
        time.sleep(3)
        r = requests.get(relay('/health'), timeout=5)
        if r.status_code == 200:
            ok("relay_server 已成功重启")
            return True
        fail(f"重启后仍不可达 HTTP {r.status_code}")
    except Exception as e:
        fail(f"重启失败: {e}")
    return False


# ══════════════════════════════════════════════
# 输出汇总
# ══════════════════════════════════════════════

def _print_result(cr: CheckResult):
    ms_str = f' [{cr.latency_ms}ms]' if cr.latency_ms is not None else ''
    if cr.status == 'OK':
        ok(f"{cr.name}{ms_str}: {cr.detail}")
    elif cr.status == 'FAIL':
        fail(f"{cr.name}{ms_str}: {cr.detail}")
    elif cr.status == 'WARN':
        warn(f"{cr.name}{ms_str}: {cr.detail}")
    else:
        info(f"{cr.name}: {cr.detail}")


def print_summary():
    total = len(Results)
    ok_n  = sum(1 for r in Results if r.status == 'OK')
    fail_n= sum(1 for r in Results if r.status == 'FAIL')
    warn_n= sum(1 for r in Results if r.status == 'WARN')

    _emit(f"\n{'='*56}")
    _emit(f"{_c('📋 诊断汇总', 'bold')}  共{total}项  "
          f"{_c(f'✅{ok_n}', 'green')} "
          f"{_c(f'❌{fail_n}', 'red')} "
          f"{_c(f'⚠️{warn_n}', 'yellow')}")
    _emit(f"{'='*56}")

    if fail_n:
        _emit(f"\n{_c('需要立即处理的 FAIL 项：', 'red')}")
        for r in Results:
            if r.status == 'FAIL':
                _emit(f"  ❌ {r.name}: {r.detail}")

    if warn_n:
        _emit(f"\n{_c('需要关注的 WARN 项：', 'yellow')}")
        for r in Results:
            if r.status == 'WARN':
                _emit(f"  ⚠️  {r.name}: {r.detail}")

    _emit("")
    return fail_n, warn_n


def save_report():
    report = {
        'generated': datetime.datetime.now().isoformat(),
        'summary': {
            'total': len(Results),
            'ok':    sum(1 for r in Results if r.status == 'OK'),
            'fail':  sum(1 for r in Results if r.status == 'FAIL'),
            'warn':  sum(1 for r in Results if r.status == 'WARN'),
        },
        'results': [r.to_dict() for r in Results],
    }
    os.makedirs(LOG_DIR, exist_ok=True)
    with open(REPORT_PATH, 'w', encoding='utf-8') as f:
        json.dump(report, f, ensure_ascii=False, indent=2)
    return report


def push_summary(report: dict):
    s = report['summary']
    fail_items = [r for r in report['results'] if r['status'] == 'FAIL']
    warn_items = [r for r in report['results'] if r['status'] == 'WARN']

    emoji = '🟢' if s['fail'] == 0 and s['warn'] == 0 else ('🔴' if s['fail'] > 0 else '🟡')
    title = f"{emoji} YOGA 数据源巡检 {datetime.datetime.now().strftime('%m-%d %H:%M')}"

    lines = [
        f"## 巡检结果：✅{s['ok']} ❌{s['fail']} ⚠️{s['warn']} / 共{s['total']}项\n"
    ]
    if fail_items:
        lines.append("### ❌ FAIL（需立即处理）")
        for r in fail_items:
            lines.append(f"- **{r['name']}**: {r['detail']}")
    if warn_items:
        lines.append("\n### ⚠️ WARN（需关注）")
        for r in warn_items:
            lines.append(f"- {r['name']}: {r['detail']}")
    if not fail_items and not warn_items:
        lines.append("✅ 所有数据源健康，无异常")

    push_wechat(title, '\n'.join(lines))
    _emit(f"\n📤 摘要已推送企微")


# ══════════════════════════════════════════════
# 主入口
# ══════════════════════════════════════════════

def main():
    global JSON_ONLY
    parser = argparse.ArgumentParser(description='YOGA 数据源健康医生')
    parser.add_argument('--push',  action='store_true', help='检查后推送摘要到企微')
    parser.add_argument('--fix',   action='store_true', help='检查到 relay 挂掉时自动重启')
    parser.add_argument('--json',  action='store_true', help='只输出 JSON 结果（不打印彩色）')
    parser.add_argument('--quick', action='store_true', help='快速模式：跳过 AI Key 验证（较慢）')
    args = parser.parse_args()
    JSON_ONLY = bool(args.json)

    _emit(f"\n{_c('🏥 YOGA 数据源健康医生 v1.0', 'bold')}")
    _emit(f"时间：{datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")
    _emit(f"BASE_PATH: {BASE_PATH}")

    # 五大检查模块
    check_process()
    relay_ok = check_relay_all()

    if not relay_ok and args.fix:
        restarted = try_fix_relay()
        if restarted:
            _emit("\n重启成功，重新检查 relay 端点...")
            # 清除旧的 relay 相关结果，重新检查
            global Results
            Results = [r for r in Results if 'relay' not in r.name.lower() and '端点' not in r.name]
            check_relay_all()

    check_external()
    if not args.quick:
        check_ai_keys()
    else:
        info("--quick 模式：跳过 AI Key 验证")
    check_files()

    fail_n, warn_n = print_summary()

    report = save_report()
    _emit(f"📄 详细报告已保存: {REPORT_PATH}")

    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))

    if args.push:
        push_summary(report)

    # 退出码：有 FAIL 则非0，便于 crontab/监控系统感知
    sys.exit(1 if fail_n > 0 else 0)


if __name__ == '__main__':
    main()
