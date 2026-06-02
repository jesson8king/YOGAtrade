"""
Jaeger 行情中转服务 v4 - 腾讯行情源 + 真实外盘/内盘资金流 + 东方财富5分钟K线

升级说明（v3 → v4）：
  1. 新增 /api/kline/minute 接口
     - 数据源：东方财富免费接口（无需账号，实时5分钟K线）
     - 支持批量请求多只股票
     - 返回标准化格式：[时间, 开, 高, 低, 收, 量, 额]
     - 支持 klt 参数：1=1分钟, 5=5分钟, 15=15分钟, 30=30分钟, 60=60分钟
  
  2. 新增 /api/kline/history 接口
     - 东方财富历史K线（支持复权）
     - 用于策略脚本补拉近期数据
  
  3. /api/tushare 接口已内置（v3末尾追加）
  
  4. 优化快照并发：snapshot_all 支持最多 200 只批量请求

东方财富接口说明：
  secid 格式：1.600519（上证）/ 0.000001（深证）
  klt：K线类型（1/5/15/30/60/101=日/102=周/103=月）
  fqt：复权类型（0=不复权, 1=前复权, 2=后复权）
  lmt：最大条数（默认100，最大3000）

  API URL:
    http://push2.eastmoney.com/api/qt/stock/kline/get
    ?secid=1.600519&klt=5&fqt=0&lmt=240
    &fields1=f1,f2,f3,f4,f5,f6
    &fields2=f51,f52,f53,f54,f55,f56,f57,f58

  响应中 klines 字段：每条格式
    "2026-03-15 14:55,1565.24,1570.51,1564.80,1566.01,3587,559834688"
    字段：时间,开盘,收盘,最高,最低,成交量(手),成交额(元)
"""

try:
    from flask import Flask, jsonify, request
except ModuleNotFoundError as e:
    import sys as _sys
    if e.name == 'flask':
        print(
            '❌ relay_server 依赖缺失: flask。'
            '请在运行 relay_server.py 的 Python 环境安装 Flask，或优先使用 relay-tunnel。',
            file=_sys.stderr,
            flush=True,
        )
        raise SystemExit(78)
    raise
import subprocess
import json
import requests as _requests
import time
import re
import datetime
import threading
import contextlib
from kpl_engine import get_engine as get_kpl_engine, shutdown_engine as shutdown_kpl_engine
import atexit


# ============================================================
# 单实例防护（V13.0）— 端口检测 + PID 锁 双保险
# ============================================================
import socket as _sock, os as _os, sys as _sys

_PID_FILE = _os.path.join(_os.path.dirname(_os.path.abspath(__file__)), '.relay.pid')

def _ensure_singleton(port=5088):
    # 1. 端口检测
    s = _sock.socket(_sock.AF_INET, _sock.SOCK_STREAM)
    try:
        s.bind(('127.0.0.1', port))
        s.close()
    except OSError:
        print(f'❌ 端口 {port} 已被占用，relay 已在运行，退出')
        _sys.exit(0)
    # 2. PID 锁
    if _os.path.exists(_PID_FILE):
        old_pid = open(_PID_FILE).read().strip()
        if old_pid.isdigit() and _os.path.exists(f'/proc/{old_pid}'):
            print(f'❌ relay 已在运行(PID={old_pid})，退出')
            _sys.exit(0)
    open(_PID_FILE, 'w').write(str(_os.getpid()))
    import atexit
    atexit.register(lambda: _os.remove(_PID_FILE) if _os.path.exists(_PID_FILE) else None)

_ensure_singleton()


# === V13.5 数据入库 ===
try:
    from jaeger_data_store import get_store
    STORE_ENABLED = True
except ImportError:
    STORE_ENABLED = False

app = Flask(__name__)

# ============================================================
# KPL 引擎初始化(放在 Flask app 创建之后,任何路由之前)
# ============================================================
_kpl_engine = None

def _init_kpl():
    """启动时初始化 KPL 引擎(后台 socket 自动启动)"""
    global _kpl_engine
    try:
        _kpl_engine = get_kpl_engine()
        app.logger.info("[KPL] 引擎已初始化")
        atexit.register(shutdown_kpl_engine)
    except Exception as e:
        app.logger.error(f"[KPL] 引擎初始化失败: {e}")

# 仅主进程初始化(避免 Flask debug 模式 reloader 双启动 socket)
if _os.environ.get("WERKZEUG_RUN_MAIN") == "true" or not app.debug:
    _init_kpl()

def _load_api_secret():
    env_secret = _os.environ.get("YOGA_RELAY_SECRET")
    if env_secret:
        return env_secret
    base = _os.environ.get("YOGA_BASE_PATH", _os.path.dirname(_os.path.abspath(__file__)))
    for candidate in (
        _os.path.join(base, "config.local.json"),
        _os.path.join(base, "config.json"),
    ):
        try:
            if _os.path.exists(candidate):
                with open(candidate, "r", encoding="utf-8") as f:
                    data = json.load(f)
                secret = data.get("relay_secret")
                if secret:
                    return secret
        except Exception:
            continue
    return ""


API_SECRET = _load_api_secret()
_cache = {}
CACHE_TTL = 8   # 快照缓存8秒
KLINE_CACHE_TTL = 60  # K线缓存60秒（5分钟图一分钟更新一次就够）


# ══════════════════════════════════════════════
# 基础工具
# ══════════════════════════════════════════════

def run_noisy_fetch(fetch_func):
    """Run noisy third-party calls with stdout/stderr captured to a relay log file."""
    base_path = _os.environ.get("YOGA_BASE_PATH", _os.path.dirname(_os.path.abspath(__file__)))
    log_dir = _os.path.join(base_path, "logs")
    _os.makedirs(log_dir, exist_ok=True)
    log_path = _os.path.join(log_dir, "relay_third_party_stdio.log")
    with open(log_path, "a", encoding="utf-8", buffering=1) as handle:
        with contextlib.redirect_stdout(handle), contextlib.redirect_stderr(handle):
            return fetch_func()


def check_auth():
    if not API_SECRET:
        return False
    token = request.headers.get('X-Auth-Token', '') or request.args.get('token', '')
    return token == API_SECRET


def get_cached(key, fetch_func, ttl=CACHE_TTL):
    now = time.time()
    if key in _cache:
        if now - _cache[key]['time'] < ttl:
            return _cache[key]['data']
    data = fetch_func()
    _cache[key] = {'time': now, 'data': data}
    return data


def _relay_base_path() -> str:
    return _os.environ.get("YOGA_BASE_PATH", _os.path.dirname(_os.path.abspath(__file__)))


def _relay_track_path() -> str:
    return _os.path.join(_relay_base_path(), "track")


def _relative_relay_path(path: str) -> str:
    try:
        return _os.path.relpath(path, _relay_base_path())
    except ValueError:
        return path


def _validate_yyyymmdd(raw_date: str) -> str:
    date_key = str(raw_date).strip()
    if not re.fullmatch(r"\d{8}", date_key):
        raise ValueError("date must be YYYYMMDD")
    return date_key


_DATA_HARBOR_DATED_FILES = {
    "market_intel": "data_harbor_market_intel_{date}.json",
    "daily_review": "data_harbor_daily_review_{date}.json",
    "analysis_55": "data_harbor_55_analysis_{date}.json",
    "midday_review": "data_harbor_midday_review_{date}.json",
    "midday_55": "data_harbor_midday_55_analysis_{date}.json",
}

_DATA_HARBOR_FIXED_FILES = {
    "accuracy_report": "data_harbor_ai_accuracy_report_latest.json",
}


def _data_harbor_dated_path(kind: str, date_key: str) -> str:
    template = _DATA_HARBOR_DATED_FILES[kind]
    return _os.path.join(_relay_track_path(), template.format(date=date_key))


def _latest_data_harbor_dated_file(kind: str) -> tuple[str | None, str | None]:
    track_path = _relay_track_path()
    template = _DATA_HARBOR_DATED_FILES[kind]
    pattern = re.escape(template).replace(r"\{date\}", r"(\d{8})")
    candidates = []
    if not _os.path.isdir(track_path):
        return None, None
    for name in _os.listdir(track_path):
        match = re.fullmatch(pattern, name)
        if match:
            candidates.append((match.group(1), _os.path.join(track_path, name)))
    if not candidates:
        return None, None
    latest_date, latest_path = sorted(candidates, key=lambda item: item[0])[-1]
    return latest_path, latest_date


def _read_data_harbor_json(path: str) -> dict | list:
    with open(path, "r", encoding="utf-8") as handle:
        payload = json.load(handle)
    if not isinstance(payload, (dict, list)):
        raise ValueError("data harbor artifact must be a JSON object or array")
    return payload


def _data_harbor_artifact_meta(kind: str, path: str | None, date_key: str | None) -> dict:
    if not path:
        return {
            "kind": kind,
            "date": date_key,
            "exists": False,
            "path": None,
            "mtime": None,
            "size": None,
        }
    return {
        "kind": kind,
        "date": date_key,
        "exists": _os.path.exists(path),
        "path": _relative_relay_path(path),
        "mtime": datetime.datetime.fromtimestamp(_os.path.getmtime(path)).isoformat(timespec="seconds")
        if _os.path.exists(path) else None,
        "size": _os.path.getsize(path) if _os.path.exists(path) else None,
    }


def _serve_data_harbor_dated_artifact(kind: str):
    if not check_auth():
        return jsonify({"error": "unauthorized"}), 401
    raw_date = request.args.get("date", "")
    try:
        if raw_date:
            date_key = _validate_yyyymmdd(raw_date)
            path = _data_harbor_dated_path(kind, date_key)
        else:
            path, date_key = _latest_data_harbor_dated_file(kind)
    except ValueError as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400

    if not path or not _os.path.exists(path):
        expected_path = _data_harbor_dated_path(kind, date_key) if date_key else None
        return jsonify({
            "ok": False,
            "error": "missing data harbor artifact",
            "kind": kind,
            "date": date_key,
            "expected_path": _relative_relay_path(expected_path) if expected_path else None,
        }), 404

    try:
        payload = _read_data_harbor_json(path)
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        return jsonify({
            "ok": False,
            "error": str(exc),
            "kind": kind,
            "date": date_key,
            "path": _relative_relay_path(path),
        }), 500

    return jsonify({
        "ok": True,
        "kind": kind,
        "date": date_key,
        "path": _relative_relay_path(path),
        "data": payload,
    })


def fetch_qq_batch(codes_str: str) -> str:
    """用 curl 调腾讯行情，GBK 解码"""
    try:
        result = subprocess.run(
            ['/usr/bin/curl', '-s', '--connect-timeout', '15', '--max-time', '30',
             f'http://qt.gtimg.cn/q={codes_str}'],
            capture_output=True, timeout=35
        )
        return result.stdout.decode('gbk', errors='replace')
    except Exception as e:
        print(f'curl error: {e}')
        return ''


def parse_qq_line(line: str) -> dict | None:
    """解析腾讯行情单行，v3/v4 包含外盘内盘"""
    if not line:
        return None
    if line.startswith('v_sh'):
        prefix = 'sh'
    elif line.startswith('v_sz'):
        prefix = 'sz'
    else:
        return None

    match = re.match(r'v_\w+="(.+)"', line.strip())
    if not match:
        return None

    parts = match.group(1).split('~')
    if len(parts) < 30:
        return None

    try:
        price = float(parts[3]) if parts[3] else 0.0
        code  = parts[2] if parts[2] else parts[1]
    except (IndexError, ValueError):
        return None

    def _f(idx, default=0.0):
        try:
            v = parts[idx]
            return float(v) if v else default
        except (IndexError, ValueError):
            return default

    def _i(idx, default=0):
        try:
            v = parts[idx]
            return int(float(v)) if v else default
        except (IndexError, ValueError):
            return default

    return {
        'code':          code,
        'name':          parts[1] if len(parts) > 1 else '',
        'price':         price,
        'pre_close':     _f(4),
        'open':          _f(5),
        'volume':        _i(6),
        'buy_vol':       _i(7),        # 外盘
        'sell_vol':      _i(8),        # 内盘
        'high':          _f(33),
        'low':           _f(34),
        'amount':        _f(37),       # 万元
        'turnover_rate': _f(38),
        'circ_mv':       _f(44),       # 亿元
        'total_mv':      _f(45),
        'limit_up':      _f(47),
        'limit_down':    _f(48),
    }


def build_qq_codes(symbol_list: list) -> str:
    """代码转腾讯格式（BUG-FIX: 上证指数000001误映射为深市平安银行）"""
    # 上证系列指数代码（纯6位数字，但属于上交所）
    SH_INDEX_CODES = {
        '000001',  # 上证指数
        '000002',  # 上证A股
        '000003',  # 上证B股
        '000010',  # 上证180
        '000016',  # 上证50
        '000300',  # 沪深300
        '000688',  # 科创50
        '000905',  # 中证500
        '000852',  # 中证1000
    }
    result = []
    for s in symbol_list:
        s = str(s).strip().lower()
        if s.startswith('sh') or s.startswith('sz'):
            result.append(s)
        elif s in SH_INDEX_CODES:
            result.append('sh' + s)   # 上证指数 -> sh前缀
        elif s.startswith('0') or s.startswith('3'):
            result.append('sz' + s)
        elif s.startswith('6') or s.startswith('9'):
            result.append('sh' + s)
        else:
            result.append('sh' + s)
    return ','.join(result)



# ══════════════════════════════════════════════
# 东方财富 K线工具
# ══════════════════════════════════════════════

def _to_eastmoney_secid(code: str) -> str:
    """
    将 6位代码 或 ts_code 转为东方财富 secid 格式。
    上证：1.600519  深证：0.000001
    """
    code = str(code).strip()
    # 去掉后缀
    if '.' in code:
        num, mkt = code.split('.')
        if mkt.upper() == 'SH':
            return f'1.{num}'
        else:
            return f'0.{num}'
    # 纯6位
    if code.startswith('6') or code.startswith('9'):
        return f'1.{code}'
    return f'0.{code}'


def fetch_eastmoney_kline(code: str, klt: int = 5, lmt: int = 240, fqt: int = 0) -> list:
    """
    从东方财富拉取 K 线数据。

    参数：
      code: 股票代码（6位数字、ts_code、或 secid 格式）
      klt:  K线类型（1/5/15/30/60）
      lmt:  最大条数
      fqt:  复权（0不复权/1前复权/2后复权）

    返回：
      [{'time': '2026-03-15 14:55',
        'open': 1565.24, 'high': 1570.51, 'low': 1564.80, 'close': 1566.01,
        'volume': 3587, 'amount': 559834688}, ...]
      按时间升序排列。
    """
    secid = _to_eastmoney_secid(code)
    url = 'http://push2.eastmoney.com/api/qt/stock/kline/get'
    params = {
        'secid':   secid,
        'klt':     klt,
        'fqt':     fqt,
        'lmt':     lmt,
        'fields1': 'f1,f2,f3,f4,f5,f6',
        'fields2': 'f51,f52,f53,f54,f55,f56,f57,f58',
        'cb':      '',
    }
    try:
        resp = _requests.get(url, params=params, timeout=10)
        resp.raise_for_status()
        j = resp.json()

        klines_raw = j.get('data', {})
        if klines_raw is None:
            return []
        klines_raw = klines_raw.get('klines', [])
        if not klines_raw:
            return []

        result = []
        for item in klines_raw:
            parts = item.split(',')
            if len(parts) < 7:
                continue
            try:
                result.append({
                    'time':   parts[0],
                    'open':   float(parts[1]),
                    'close':  float(parts[2]),
                    'high':   float(parts[3]),
                    'low':    float(parts[4]),
                    'volume': int(float(parts[5])),    # 手
                    'amount': float(parts[6]),          # 元
                })
            except (ValueError, IndexError):
                continue

        return result  # 已是升序（东方财富默认）

    except Exception as e:
        print(f'[EastMoney] fetch {code} klt={klt} error: {e}')
        return []


# ══════════════════════════════════════════════
# 原有路由（保持 v3 完全兼容）
# ══════════════════════════════════════════════

@app.route('/health', methods=['GET'])
def health():
    """健康检查 — V13.5c 增强: 包含 Tushare 连通性状态"""
    result = {
        'status': 'ok',
        'time': datetime.datetime.now().isoformat(),
        'tushare_fail_count': _ts_fail_count,
    }
    # 快速 Tushare 探测（仅在失败计数>0时执行，避免增加正常延迟）
    if _ts_fail_count > 0:
        try:
            pro = _get_ts_pro()
            df = pro.trade_cal(exchange='SSE', start_date='20260101', end_date='20260102')
            result['tushare_ok'] = df is not None and not df.empty
        except Exception:
            result['tushare_ok'] = False
    else:
        result['tushare_ok'] = True
    return jsonify(result)


@app.route('/api/test', methods=['GET', 'POST'])
def test_fetch():
    if not check_auth():
        return jsonify({'error': 'unauthorized'}), 401
    test_codes = 'sh000001,sz000001,sh600519,sz000858,sz300750'
    raw = fetch_qq_batch(test_codes)
    results = []
    for line in raw.strip().split('\n'):
        parsed = parse_qq_line(line.strip())
        if parsed:
            results.append(parsed)
    return jsonify({
        'count':  len(results),
        'time':   datetime.datetime.now().isoformat(),
        'data':   results
    })


def _do_snapshot_batch(codes_list: list) -> list:
    all_data = []
    batch_size = 80
    for i in range(0, len(codes_list), batch_size):
        batch    = codes_list[i:i + batch_size]
        qq_codes = build_qq_codes(batch)
        raw      = fetch_qq_batch(qq_codes)
        for line in raw.strip().split('\n'):
            parsed = parse_qq_line(line.strip())
            if parsed:
                all_data.append(parsed)
        if i + batch_size < len(codes_list):
            time.sleep(0.1)
    return all_data


@app.route('/api/snapshot/batch', methods=['POST'])
def snapshot_batch():
    if not check_auth():
        return jsonify({'error': 'unauthorized'}), 401
    req = request.get_json()
    if not req:
        return jsonify({'error': 'invalid json'}), 400
    codes_list = req.get('codes', [])
    if not codes_list:
        return jsonify({'error': 'codes is empty'}), 400
    all_data = _do_snapshot_batch(codes_list)
    return jsonify({
        'count': len(all_data),
        'time':  datetime.datetime.now().isoformat(),
        'data':  all_data
    })


@app.route('/api/snapshot/full', methods=['POST'])
def snapshot_full():
    return snapshot_batch()


@app.route('/api/snapshot/all', methods=['GET'])
def snapshot_all():
    if not check_auth():
        return jsonify({'error': 'unauthorized'}), 401
    codes_param = request.args.get('codes', '')
    if not codes_param:
        return jsonify({'error': 'codes parameter required'}), 400
    codes_list = [c.strip() for c in codes_param.split(',')]
    def fetch():
        return _do_snapshot_batch(codes_list)
    data = get_cached(f'all_{codes_param}', fetch)
    return jsonify({
        'count': len(data),
        'time':  datetime.datetime.now().isoformat(),
        'data':  data
    })


@app.route('/api/proxy', methods=['POST'])
def api_proxy():
    if not check_auth():
        return jsonify({'error': 'auth'}), 403
    body = request.json or {}
    url  = body.get('url', '')
    params = body.get('params', {})
    if not url:
        return jsonify({'error': 'missing url'}), 400
    try:
        resp = _requests.get(url, params=params, timeout=15)
        try:
            return jsonify(resp.json())
        except Exception:
            return resp.text, resp.status_code
    except Exception as e:
        return jsonify({'error': str(e)}), 500


@app.route('/api/fundflow/batch', methods=['POST'])
def fundflow_batch():
    """资金流向接口 v3 - 外盘/内盘真实数据"""
    if not check_auth():
        return jsonify({'error': 'unauthorized'}), 401
    req = request.get_json()
    if not req:
        return jsonify({'error': 'invalid json'}), 400
    codes_list = req.get('codes', [])
    if not codes_list:
        return jsonify({'error': 'codes empty'}), 400

    all_data = []
    batch_size = 80

    for i in range(0, len(codes_list), batch_size):
        batch    = codes_list[i:i + batch_size]
        qq_codes = build_qq_codes(batch)
        raw      = fetch_qq_batch(qq_codes)

        for line in raw.strip().split('\n'):
            parsed = parse_qq_line(line.strip())
            if not parsed:
                continue
            price      = parsed.get('price', 0)
            pre_close  = parsed.get('pre_close', 0)
            circ_mv    = parsed.get('circ_mv', 0)
            amount_wan = parsed.get('amount', 0)
            buy_vol    = parsed.get('buy_vol', 0)
            sell_vol   = parsed.get('sell_vol', 0)
            total_vol  = parsed.get('volume', 0)
            circ_mv_wan = circ_mv * 10000

            if buy_vol > 0 or sell_vol > 0:
                avg_price   = (price + pre_close) / 2 if price > 0 and pre_close > 0 else price
                net_vol     = buy_vol - sell_vol
                net_vol_pct = net_vol / total_vol * 100 if total_vol > 0 else 0.0
                main_net    = round(net_vol * avg_price * 100 / 10000, 2)
                main_pct    = round(main_net / circ_mv_wan * 100, 4) if circ_mv_wan > 0 else 0.0
                all_data.append({
                    'code': parsed['code'], 'buy_vol': buy_vol, 'sell_vol': sell_vol,
                    'net_vol': net_vol, 'net_vol_pct': round(net_vol_pct, 2),
                    'main_net': main_net, 'main_pct': main_pct,
                    'retail_net': 0.0, 'retail_pct': 0.0,
                    'total': round(amount_wan, 2), 'estimated': False,
                })
            else:
                pct = (price - pre_close) / pre_close * 100 if pre_close > 0 else 0.0
                extra = min(abs(pct) / 100 * 2, 0.10)
                if pct > 0.05:
                    mr = 0.55 + extra
                elif pct < -0.05:
                    mr = -0.45 - extra
                else:
                    mr = 0.0
                est_net = round(amount_wan * mr, 2)
                est_pct = round(est_net / circ_mv_wan * 100, 4) if circ_mv_wan > 0 else 0.0
                all_data.append({
                    'code': parsed['code'], 'buy_vol': 0, 'sell_vol': 0,
                    'net_vol': 0, 'net_vol_pct': 0.0,
                    'main_net': est_net, 'main_pct': est_pct,
                    'retail_net': 0.0, 'retail_pct': 0.0,
                    'total': round(amount_wan, 2), 'estimated': True,
                })

        if i + batch_size < len(codes_list):
            time.sleep(0.1)

    # 统计真实 vs 估算
    real_count = sum(1 for d in all_data if not d['estimated'])
    est_count  = len(all_data) - real_count
    print(f'[fundflow] {len(all_data)} 只（{real_count}只真实外内盘，{est_count}只估算）')

    return jsonify({
        'count': len(all_data),
        'time':  datetime.datetime.now().isoformat(),
        'data':  all_data
    })


# ══════════════════════════════════════════════
# v4 新增：东方财富 K 线接口
# ══════════════════════════════════════════════

@app.route('/api/kline/minute', methods=['POST'])
def kline_minute():
    """
    批量获取分钟K线（东方财富数据源）。

    请求体：
      {
        "codes":  ["600519", "000001", "300265.SZ"],  # 支持多种格式
        "klt":    5,      # K线类型：1/5/15/30/60（默认5）
        "lmt":    120,    # 每只股票最多条数（默认120根≈10小时）
        "fqt":    0       # 复权：0不复权/1前复权（默认0）
      }

    响应：
      {
        "count": 3,
        "klt":   5,
        "time":  "...",
        "data":  {
          "600519": [
            {"time": "2026-03-15 14:55", "open": 1565.24, "high": 1570.51,
             "low": 1564.80, "close": 1566.01, "volume": 3587, "amount": 559834688},
            ...
          ],
          "000001": [...]
        }
      }
    """
    if not check_auth():
        return jsonify({'error': 'unauthorized'}), 401

    body = request.get_json()
    if not body:
        return jsonify({'error': 'invalid json'}), 400

    codes = body.get('codes', [])
    klt   = int(body.get('klt',  5))
    lmt   = int(body.get('lmt',  120))
    fqt   = int(body.get('fqt',  0))

    if not codes:
        return jsonify({'error': 'codes empty'}), 400

    if klt not in (1, 5, 15, 30, 60):
        return jsonify({'error': 'klt must be 1/5/15/30/60'}), 400

    result = {}
    for code in codes:
        # 去标准化代码（去后缀，保留6位）
        clean = str(code).split('.')[0][-6:]
        cache_key = f'kline_{clean}_{klt}_{fqt}'

        def _fetch(c=clean, k=klt, l=lmt, f=fqt):
            bars = fetch_eastmoney_kline(c, klt=k, lmt=l, fqt=f)
            if not bars:  # 2026-04-01 fix: 东财被封，回退腾讯源
                bars = fetch_qq_kline_minute(c, klt=k, lmt=l)
            return bars

        klines = get_cached(cache_key, _fetch, ttl=KLINE_CACHE_TTL)
        result[clean] = klines

    return jsonify({
        'count': len(result),
        'klt':   klt,
        'time':  datetime.datetime.now().isoformat(),
        'data':  result
    })


@app.route('/api/kline/history', methods=['POST'])
def kline_history():
    """
    获取历史日线 K线（东方财富数据源，前复权）。

    请求体：
      {
        "codes": ["600519"],
        "lmt":   250,    # 条数（默认250交易日≈1年）
        "fqt":   1       # 复权类型（1=前复权，默认1）
      }

    适合用于：策略脚本在无本地缓存时补拉历史数据。
    """
    if not check_auth():
        return jsonify({'error': 'unauthorized'}), 401

    body  = request.get_json() or {}
    codes = body.get('codes', [])
    lmt   = int(body.get('lmt',  250))
    fqt   = int(body.get('fqt',  1))

    if not codes:
        return jsonify({'error': 'codes empty'}), 400

    result = {}
    for code in codes:
        clean = str(code).split('.')[0][-6:]
        cache_key = f'hist_{clean}_{lmt}_{fqt}'

        def _fetch(c=clean, l=lmt, f=fqt):
            return fetch_eastmoney_kline(c, klt=101, lmt=l, fqt=f)  # klt=101=日线

        klines = get_cached(cache_key, _fetch, ttl=300)  # 5分钟缓存
        result[clean] = klines

    return jsonify({
        'count': len(result),
        'time':  datetime.datetime.now().isoformat(),
        'data':  result
    })


# ══════════════════════════════════════════════
# Tushare 代理（v3 追加，保持兼容）
# ══════════════════════════════════════════════

_ts_pro  = None
_ts_lock = threading.Lock()
_ts_fail_count = 0          # 连续失败计数
_TS_FAIL_THRESHOLD = 3      # 连续失败 N 次后自动重建单例
_ts_last_rebuild = 0        # 上次重建时间戳
_TS_REBUILD_COOLDOWN = 30   # 重建冷却时间（秒），防止高频重建

def _create_ts_pro():
    """创建新的 Tushare pro 实例（内部调用，不加锁）"""
    import tushare as ts, json
    try:
        base = _os.environ.get("YOGA_BASE_PATH", _os.path.dirname(_os.path.abspath(__file__)))
        token = _os.environ.get("YOGA_TUSHARE_TOKEN", "")
        if not token:
            for candidate in (
                _os.path.join(base, "config.local.json"),
                _os.path.join(base, "config.json"),
            ):
                if _os.path.exists(candidate):
                    try:
                        cfg = json.load(open(candidate, "r", encoding="utf-8"))
                        token = cfg.get("tushare_token", "")
                    except Exception:
                        continue
                if token:
                    break
    except Exception:
        token = ""
    if not token:
        raise RuntimeError("tushare_token 未配置")
    ts.set_token(token)
    pro = ts.pro_api(token)
    # 官方token直连，不覆盖 __http_url（SDK默认 waditu.com/dataapi）
    return pro

def _get_ts_pro():
    global _ts_pro
    with _ts_lock:
        if _ts_pro is None:
            _ts_pro = _create_ts_pro()
            print(f"[Tushare] 代理实例已创建")
        return _ts_pro

def _rebuild_ts_pro(reason="unknown"):
    """强制重建 Tushare 单例（线程安全）"""
    global _ts_pro, _ts_fail_count, _ts_last_rebuild
    now = time.time()
    with _ts_lock:
        # 冷却期内不重建
        if now - _ts_last_rebuild < _TS_REBUILD_COOLDOWN:
            return _ts_pro
        _ts_pro = _create_ts_pro()
        _ts_fail_count = 0
        _ts_last_rebuild = now
        print(f"[Tushare] 单例已重建 — 原因: {reason}")
        return _ts_pro


@app.route('/api/tushare', methods=['POST'])
def tushare_proxy():
    """Tushare API 代理 — V13.5c 韧性增强：失败时自动重建单例并重试"""
    global _ts_fail_count
    if not check_auth():
        return jsonify({'error': 'auth'}), 403
    body     = request.json or {}
    api_name = body.get('api_name', '')
    params   = body.get('params', {})
    fields   = body.get('fields', '')
    if not api_name:
        return jsonify({'error': 'missing api_name'}), 400

    def _do_call(pro_instance):
        func = getattr(pro_instance, api_name)
        kw   = dict(params)
        if fields:
            kw['fields'] = fields
        import pandas as pd
        df = func(**kw)
        if df is None or (hasattr(df, 'empty') and df.empty):
            return jsonify({'data': [], 'count': 0})
        import math
        records = df.to_dict(orient='records')
        for r in records:
            for k, v in r.items():
                if isinstance(v, float) and (math.isnan(v) or math.isinf(v)):
                    r[k] = None
        return jsonify({'data': records, 'count': len(records)})

    # 第一次尝试
    try:
        pro = _get_ts_pro()
        resp = _do_call(pro)
        _ts_fail_count = 0  # 成功，重置计数
        return resp
    except Exception as e1:
        _ts_fail_count += 1
        err_msg = str(e1)
        print(f"[Tushare] {api_name} 失败({_ts_fail_count}次): {err_msg[:120]}")

        # 达到阈值或连接类错误 → 重建单例并重试
        conn_errors = ('Connection', 'Timeout', 'refused', 'reset', 'Broken', 'Disconnected')
        should_retry = _ts_fail_count >= _TS_FAIL_THRESHOLD or any(k in err_msg for k in conn_errors)

        if should_retry:
            try:
                pro = _rebuild_ts_pro(reason=f"{api_name}: {err_msg[:80]}")
                resp = _do_call(pro)
                _ts_fail_count = 0
                print(f"[Tushare] 重建后重试成功: {api_name}")
                return resp
            except Exception as e2:
                print(f"[Tushare] 重建后仍失败: {api_name}: {e2}")
                return jsonify({'error': str(e2)}), 500

        return jsonify({'error': err_msg}), 500


# ══════════════════════════════════════════════
# 启动
# ══════════════════════════════════════════════

# ══════════════════════════════════════════════
# AKShare 扩展路由 (v4.1) - 个股新闻
# ══════════════════════════════════════════════

try:
    import akshare as _ak
    _AK_OK = True
except ImportError:
    _AK_OK = False

_AK_NEWS_TTL = 60  # 新闻缓存60秒


@app.route("/api/akshare/news", methods=["GET", "POST"])
def akshare_news():
    """个股新闻（东财）
    POST {"symbols": ["000533", "688802"], "limit": 15}
    POST {"symbol": "000533", "limit": 15}
    返回: {"ok": true, "data": {"000533": [news_item, ...], ...}}
    """
    if not check_auth():
        return jsonify({"error": "unauthorized"}), 401
    if not _AK_OK:
        return jsonify({"error": "akshare not available"}), 500

    params  = request.json or request.args.to_dict()
    limit   = int(params.get("limit", 15))
    symbols = list(params.get("symbols") or [])
    if not symbols:
        s = str(params.get("symbol", ""))
        if s:
            symbols = [s]
    if not symbols:
        return jsonify({"error": "symbol or symbols required"}), 400

    symbols = [str(c).split(".")[0].zfill(6) for c in symbols]

    import concurrent.futures

    def _fetch_one(sym):
        key = "ak_news_" + sym
        def _do():
            df = _ak.stock_news_em(symbol=sym)
            # [V17.2fix] 源头时效过滤: 丢弃超过48小时的旧新闻
            if '发布时间' in df.columns:
                import datetime as _dt
                cutoff = _dt.datetime.now() - _dt.timedelta(hours=48)
                try:
                    import pandas as pd
                    df['_pub_dt'] = pd.to_datetime(df['发布时间'], errors='coerce')
                    df = df[df['_pub_dt'] >= cutoff]
                    df = df.drop(columns=['_pub_dt'])
                except Exception:
                    pass  # 解析失败不阻塞
            df = df.head(limit)
            records = df.to_dict(orient="records")
            for r in records:
                for k, v in list(r.items()):
                    if isinstance(v, float) and v != v:
                        r[k] = None
            return records
        try:
            return sym, get_cached(key, _do, _AK_NEWS_TTL)
        except Exception:
            return sym, []

    result = {}
    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as ex:
        for sym, data in ex.map(_fetch_one, symbols):
            result[sym] = data

    return jsonify({
        "ok":    True,
        "count": sum(len(v) for v in result.values()),
        "data":  result,
    })



# ============================================================
# AkShare 扩展接口 Phase 1
# ============================================================

_AK_SHORT_TTL  = 300   # 5分钟，盘中数据

# ──────────────────────────────────────────────
# P0: 板块资金流持久化磁盘缓存兜底（AKShare超时时使用）
# ──────────────────────────────────────────────
import json as _json_disk
import os as _os
_BLOCKFLOW_DISK_DIR = _os.path.join(_os.path.dirname(_os.path.abspath(__file__)), "track")

def _blockflow_disk_save(sector: str, data: list):
    """写入磁盘缓存（成功拉取后立即更新）"""
    try:
        import os, time; import json as _json_disk
        os.makedirs(_BLOCKFLOW_DISK_DIR, exist_ok=True)
        path = os.path.join(_BLOCKFLOW_DISK_DIR, f'blockflow_cache_{sector}.json')
        tmp  = path + '.tmp'
        with open(tmp, 'w', encoding='utf-8') as fh:
            _json_disk.dump({'ts': time.time(), 'data': data}, fh, ensure_ascii=False)
        os.replace(tmp, path)
    except Exception as _e:
        print(f'[BlockFlowCache] 磁盘写入失败: {_e}')

def _blockflow_disk_load(sector: str, max_age_hours: float = 4.0) -> list:
    """读取磁盘缓存（距上次成功不超过 max_age_hours 小时则可用）"""
    try:
        import os, time; import json as _json_disk
        path = os.path.join(_BLOCKFLOW_DISK_DIR, f'blockflow_cache_{sector}.json')
        if not os.path.exists(path):
            return []
        with open(path, 'r', encoding='utf-8') as fh:
            obj = _json_disk.load(fh)
        age_h = (time.time() - obj.get('ts', 0)) / 3600
        if age_h <= max_age_hours:
            print(f'[BlockFlowCache] 使用磁盘缓存兜底(sector={sector}, age={age_h:.1f}h)')
            return obj.get('data', [])
        return []
    except Exception as _e:
        print(f'[BlockFlowCache] 磁盘读取失败: {_e}')
        return []

_AK_MEDIUM_TTL = 3600  # 1小时，日频数据
_AK_LONG_TTL   = 86400 # 24小时，低频数据

# --- 1. 北向资金每日净买入 ---
@app.route("/api/akshare/northbound", methods=["GET"])
def ak_northbound():
    days = int(request.args.get("days", 10))
    def _do():
        df = run_noisy_fetch(lambda: _ak.stock_hsgt_hist_em(symbol="北向资金"))
        df = df.dropna(subset=["当日成交净买额"])
        df = df.tail(days)[["日期","当日成交净买额","买入成交额","卖出成交额","历史累计净买额","沪深300","沪深300-涨跌幅"]]
        records = df.to_dict(orient="records")
        for r in records:
            for k, v in list(r.items()):
                if hasattr(v, "item"):
                    r[k] = v.item()
                elif isinstance(v, float) and v != v:
                    r[k] = None
                elif hasattr(v, "isoformat"):
                    r[k] = str(v)
        return records
    try:
        data = get_cached("ak_northbound", _do, _AK_SHORT_TTL)
        return jsonify({"ok": True, "count": len(data), "data": data})
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)}), 500


# --- 2. 龙虎榜 ---
@app.route("/api/akshare/dragon_tiger", methods=["GET"])
def ak_dragon_tiger():
    trade_date = request.args.get("date", "")
    def _do():
        df = run_noisy_fetch(
            lambda: _ak.stock_lhb_detail_em(start_date=trade_date, end_date=trade_date)
            if trade_date
            else _ak.stock_lhb_detail_em()
        )
        df = df.head(200)
        records = df.to_dict(orient="records")
        for r in records:
            for k, v in list(r.items()):
                if hasattr(v, "item"):
                    r[k] = v.item()
                elif isinstance(v, float) and v != v:
                    r[k] = None
        return records
    cache_key = f"ak_dragon_tiger_{trade_date}"
    try:
        data = get_cached(cache_key, _do, _AK_MEDIUM_TTL)
        return jsonify({"ok": True, "count": len(data), "data": data})
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)}), 500


# --- 3. 板块资金流向（概念板块）---
@app.route("/api/akshare/block_flow", methods=["GET"])
def ak_block_flow():
    # sector: concept(默认) / industry
    sector = request.args.get("sector", "concept")
    top_n  = int(request.args.get("top", 0))   # 0=全部
    def _do():
        if sector == "industry":
            df = run_noisy_fetch(lambda: _ak.stock_fund_flow_industry(symbol="即时"))
        else:
            df = run_noisy_fetch(lambda: _ak.stock_fund_flow_concept(symbol="即时"))
        # 统一字段：序号/行业/净额/涨跌幅/领涨股
        records = df.to_dict(orient="records")
        for r in records:
            for k, v in list(r.items()):
                if hasattr(v, "item"):
                    r[k] = v.item()
                elif isinstance(v, float) and v != v:
                    r[k] = None
        return records
    cache_key = f"ak_block_flow_{sector}"
    try:
        data = get_cached(cache_key, _do, _AK_SHORT_TTL)
        if data:
            _blockflow_disk_save(sector, data)   # P0: 成功则更新磁盘缓存
        if top_n > 0:
            data = data[:top_n]
        return jsonify({"ok": True, "count": len(data), "data": data})
    except Exception as e:
        # P0: AKShare失败时，尝试磁盘缓存兜底（最多4小时内的数据）
        fallback = _blockflow_disk_load(sector, max_age_hours=4.0)
        if fallback:
            if top_n > 0:
                fallback = fallback[:top_n]
            return jsonify({"ok": True, "count": len(fallback), "data": fallback,
                            "fallback": True, "fallback_reason": str(e)})
        return jsonify({"ok": False, "error": str(e), "fallback": False}), 500




# --- 个股所属概念板块反查 ---
_concept_reverse_cache = {}  # {code: [c1, c2, ...]}
_concept_reverse_ts = 0
_concept_building = False
def _rebuild_concept_reverse_index_safe():
    global _concept_building
    try:
        _rebuild_concept_reverse_index()
    finally:
        _concept_building = False


def _rebuild_concept_reverse_index():
    """从热门概念板块中构建 code->concepts 反向索引"""
    global _concept_reverse_cache, _concept_reverse_ts
    import time as _time
    
    try:
        df_flow = _ak.stock_fund_flow_concept(symbol="即时")
        concept_names = df_flow["行业"].tolist() if "行业" in df_flow.columns else []
    except Exception as e:
        print(f"[ConceptIndex] 获取概念列表失败: {e}")
        return
    
    if not concept_names:
        return
    
    # 只查前30个热门（减少请求量）
    top_concepts = concept_names[:30]
    
    reverse = {}
    success_count = 0
    
    for cn in top_concepts:
        try:
            df_cons = _ak.stock_board_concept_cons_em(symbol=cn)
            if df_cons is not None and not df_cons.empty:
                codes_col = None
                for col in ["代码", "code", "stock_code"]:
                    if col in df_cons.columns:
                        codes_col = col
                        break
                if codes_col:
                    for c in df_cons[codes_col].values:
                        c = str(c).strip()
                        if c:
                            if c not in reverse:
                                reverse[c] = []
                            reverse[c].append(cn)
                    success_count += 1
            _time.sleep(0.3)
        except:
            _time.sleep(0.5)
            continue
    
    if reverse:
        _concept_reverse_cache = reverse
        _concept_reverse_ts = _time.time()
        print(f"[ConceptIndex] 索引完成: {success_count}个概念, {len(reverse)}只股票")



# --- 4. 个股融资融券余额 ---
@app.route("/api/akshare/margin_detail", methods=["POST"])
def ak_margin_detail():
    """
    按日期拉全市场融资融券数据，再按 symbols 过滤。
    body: {"symbols": ["000001","600000"], "date": "20260318"}  # date 可选
    v2: 自动回退到最近有数据的交易日（最多回退5天）
    """
    import datetime as _dt
    body    = request.get_json(force=True, silent=True) or {}
    symbols = body.get("symbols", [])
    req_date = body.get("date", "")
    if not symbols:
        return jsonify({"ok": False, "error": "symbols required"}), 400
    symbols = [str(c).split(".")[0].zfill(6) for c in symbols]

    def _clean(records):
        for r in records:
            for k, v in list(r.items()):
                if hasattr(v, "item"):
                    r[k] = v.item()
                elif isinstance(v, float) and v != v:
                    r[k] = None
                elif hasattr(v, "isoformat"):
                    r[k] = str(v)
        return records

    # 自动回退: 从请求日期开始，最多回退5天找有数据的日期
    all_data = []
    actual_date = req_date or _dt.datetime.now().strftime("%Y%m%d")
    last_error = ""
    
    for offset in range(0, 6):
        try:
            td = _dt.datetime.strptime(actual_date, "%Y%m%d") - _dt.timedelta(days=offset)
        except:
            td = _dt.datetime.now() - _dt.timedelta(days=offset)
        trade_date = td.strftime("%Y%m%d")
        
        def _get_sh(d=trade_date):
            df = _ak.stock_margin_detail_sse(date=d)
            if len(df) == 0:
                return []
            return _clean(df.to_dict(orient="records"))
        
        def _get_sz(d=trade_date):
            try:
                df = _ak.stock_margin_detail_szse(date=d)
                if len(df) == 0:
                    return []
                return _clean(df.to_dict(orient="records"))
            except Exception:
                return []
        
        try:
            sh_data = get_cached(f"ak_margin_sh_{trade_date}", lambda: _get_sh(trade_date), _AK_MEDIUM_TTL)
            sz_data = get_cached(f"ak_margin_sz_{trade_date}", lambda: _get_sz(trade_date), _AK_MEDIUM_TTL)
            combined = sh_data + sz_data
            if combined:
                all_data = combined
                actual_date = trade_date
                break
        except Exception as e:
            last_error = str(e)
            continue
    
    if not all_data:
        return jsonify({"ok": False, "error": f"最近6日均无融资数据: {last_error}"}), 500

    # 按 symbols 过滤
    result = {}
    for sym in symbols:
        matched = [
            row for row in all_data
            if str(row.get("标的证券代码", "")).zfill(6) == sym
            or str(row.get("证券代码", "")).zfill(6) == sym
        ]
        result[sym] = matched

    return jsonify({"ok": True, "count": len(result), "actual_date": actual_date, "data": result})


# --- 5. 股东人数变化（筹码集中度）---
@app.route("/api/akshare/holder_count", methods=["GET"])
def ak_holder_count():
    """
    返回个股近期股东人数变化（筹码集中度指标）。
    连续两期股东人数上升 → 筹码分散 → 危险信号。
    """
    symbol = request.args.get("symbol", "")
    if not symbol:
        return jsonify({"ok": False, "error": "symbol required"}), 400
    symbol = str(symbol).split(".")[0].zfill(6)
    cache_key = f"ak_holder_{symbol}"
    def _do():
        # stock_shareholder_change_ths: 同花顺个股股东增减持记录
        # 列: 公告日期 变动股东 变动数量 交易均价 剩余股份总数 变动期间 变动途径
        df = _ak.stock_shareholder_change_ths(symbol=symbol)
        df = df.tail(10)
        records = df.to_dict(orient="records")
        for r in records:
            for k, v in list(r.items()):
                if hasattr(v, "item"):
                    r[k] = v.item()
                elif isinstance(v, float) and v != v:
                    r[k] = None
                elif hasattr(v, "isoformat"):
                    r[k] = str(v)
        return records
    try:
        data = get_cached(cache_key, _do, _AK_LONG_TTL)
        return jsonify({"ok": True, "count": len(data), "data": data})
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)}), 500


# --- 6. 解禁计划（排雷）---
@app.route("/api/akshare/unlock_schedule", methods=["GET"])
def ak_unlock_schedule():
    days_ahead = int(request.args.get("days", 30))
    def _do():
        df = _ak.stock_restricted_release_summary_em()
        records = df.to_dict(orient="records")
        for r in records:
            for k, v in list(r.items()):
                if hasattr(v, "item"):
                    r[k] = v.item()
                elif isinstance(v, float) and v != v:
                    r[k] = None
        return records
    try:
        data = get_cached("ak_unlock", _do, _AK_LONG_TTL)
        return jsonify({"ok": True, "count": len(data), "days_ahead": days_ahead, "data": data})
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)}), 500



# --- 机构行为综合评分 ---
@app.route("/api/akshare/inst_score", methods=["GET", "POST"])
def ak_inst_score():
    """
    GET:  ?symbol=000001
    POST: {"symbols": ["000001", "600000"]}
    """
    try:
        from institutional_scorer import get_composite_score, batch_score
    except ImportError:
        import sys
        sys.path.insert(0, "/Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base")
        from institutional_scorer import get_composite_score, batch_score
    
    if request.method == "GET":
        symbol = request.args.get("symbol", "")
        if not symbol:
            return jsonify({"ok": False, "error": "symbol required"}), 400
        try:
            result = get_composite_score(symbol)
            return jsonify({"ok": True, "data": result})
        except Exception as e:
            return jsonify({"ok": False, "error": str(e)}), 500
    else:
        body = request.get_json(force=True, silent=True) or {}
        symbols = body.get("symbols", [])
        if not symbols:
            return jsonify({"ok": False, "error": "symbols required"}), 400
        try:
            results = batch_score(symbols)
            return jsonify({"ok": True, "count": len(results), "data": results})
        except Exception as e:
            return jsonify({"ok": False, "error": str(e)}), 500


@app.route("/api/data_harbor/latest", methods=["GET"])
def data_harbor_latest():
    if not check_auth():
        return jsonify({"error": "unauthorized"}), 401

    artifacts = []
    for kind in _DATA_HARBOR_DATED_FILES:
        path, date_key = _latest_data_harbor_dated_file(kind)
        artifacts.append(_data_harbor_artifact_meta(kind, path, date_key))

    for kind, file_name in _DATA_HARBOR_FIXED_FILES.items():
        path = _os.path.join(_relay_track_path(), file_name)
        artifacts.append(_data_harbor_artifact_meta(kind, path, None))

    latest_dates = [item["date"] for item in artifacts if item["date"]]
    latest_date = sorted(latest_dates)[-1] if latest_dates else None
    return jsonify({
        "ok": True,
        "latest_date": latest_date,
        "track_path": _relative_relay_path(_relay_track_path()),
        "artifacts": artifacts,
    })


@app.route("/api/data_harbor/market_intel", methods=["GET"])
def data_harbor_market_intel():
    return _serve_data_harbor_dated_artifact("market_intel")


@app.route("/api/data_harbor/daily_review", methods=["GET"])
def data_harbor_daily_review():
    return _serve_data_harbor_dated_artifact("daily_review")


@app.route("/api/data_harbor/55_analysis", methods=["GET"])
def data_harbor_55_analysis():
    return _serve_data_harbor_dated_artifact("analysis_55")


@app.route("/api/data_harbor/midday_review", methods=["GET"])
def data_harbor_midday_review():
    return _serve_data_harbor_dated_artifact("midday_review")


@app.route("/api/data_harbor/midday_55", methods=["GET"])
def data_harbor_midday_55():
    return _serve_data_harbor_dated_artifact("midday_55")




# ══════════════════════════════════════════════
# ATR(14) 实时计算（腾讯历史日K接口）
# ══════════════════════════════════════════════


def fetch_qq_kline_minute(code: str, klt: int = 5, lmt: int = 48) -> list:
    """
    新浪财经分钟K线接口（东财 push2 被封后的备用源）。
    2026-04-01: 从腾讯源改为新浪源（腾讯不支持分钟K线）。
    code: '600519' / '600519.SH' / 'sh600519'
    klt:  K线周期（5/15/30/60）
    lmt:  最大条数
    返回: [{'time','open','close','high','low','volume','amount'}, ...] 升序
    """
    raw = str(code).upper().split('.')[0][-6:]
    prefix = 'sh' if raw.startswith('6') else 'sz'
    symbol = f'{prefix}{raw}'
    url = (
        'http://money.finance.sina.com.cn/quotes_service/api/json_v2.php'
        '/CN_MarketData.getKLineData'
        f'?symbol={symbol}&scale={klt}&ma=no&datalen={lmt}'
    )
    try:
        resp = _requests.get(url, timeout=10)
        resp.raise_for_status()
        bars_raw = resp.json()
        if not isinstance(bars_raw, list):
            return []
        result = []
        for b in bars_raw:
            try:
                result.append({
                    'time':   str(b.get('day', '')),
                    'open':   float(b.get('open', 0)),
                    'close':  float(b.get('close', 0)),
                    'high':   float(b.get('high', 0)),
                    'low':    float(b.get('low', 0)),
                    'volume': float(b.get('volume', 0)),
                    'amount': 0,
                })
            except (ValueError, TypeError):
                continue
        return result
    except Exception as e:
        print(f'[Sina-KlineMin] {code} klt={klt} error: {e}')
        return []


def fetch_qq_kline_day(code: str, lmt: int = 20) -> list:
    """
    调用腾讯历史日K接口，返回 [{date,open,close,high,low}, ...] 升序。
    接口：proxy.finance.qq.com，不受东方财富/东财 IP 封锁影响。
    code 支持: '301526' / '301526.SZ' / 'sz301526'
    数据格式: [日期, 开盘, 收盘, 最高, 最低, 成交量, {}, 涨幅, 额, ""]
    """
    raw = str(code).upper().split('.')[0][-6:]
    prefix = 'sh' if raw.startswith('6') else 'sz'
    full_code = f'{prefix}{raw}'
    url = (
        'http://proxy.finance.qq.com/ifzqgtimg/appstock/app/newfqkline/get'
        f'?param={full_code},day,,,{lmt},qfq'
    )
    try:
        resp = _requests.get(url, timeout=8)
        resp.raise_for_status()
        j = resp.json()
        stock = j.get('data', {}).get(full_code, {})
        bars_raw = stock.get('qfqday', stock.get('day', []))
        result = []
        for b in bars_raw:
            try:
                result.append({
                    'date':  b[0],
                    'open':  float(b[1]),
                    'close': float(b[2]),
                    'high':  float(b[3]),
                    'low':   float(b[4]),
                })
            except (IndexError, ValueError, TypeError):
                continue
        return result  # 升序
    except Exception as e:
        print(f'[ATR] fetch_qq_kline_day {code} error: {e}')
        return []


def calc_atr14(bars: list) -> float | None:
    """
    Wilder ATR(14) 简单版：前 14 根 TR 的简单均值。
    bars: [{open,close,high,low}, ...] 升序，至少需要 15 根。
    """
    if len(bars) < 15:
        return None
    trs = []
    for i in range(1, len(bars)):
        prev_close = bars[i - 1]['close']
        h = bars[i]['high']
        l = bars[i]['low']
        tr = max(h - l, abs(h - prev_close), abs(l - prev_close))
        trs.append(tr)
    # 取最后 14 根 TR 均值（最新窗口）
    atr = sum(trs[-14:]) / 14
    return round(atr, 4)


@app.route('/api/atr', methods=['POST'])
def api_atr():
    """
    批量计算 ATR(14)。
    请求: {"codes": ["301526", "300265.SZ"]}
    返回: {"data": {"301526": {"atr_14": 0.42, "atr_pct": 3.8, "close": 11.05, "days": 15}}}
    """
    if not check_auth():
        return jsonify({'error': 'unauthorized'}), 401

    body  = request.get_json() or {}
    codes = body.get('codes', [])
    if not codes:
        return jsonify({'error': 'codes empty'}), 400

    result = {}
    for code in codes[:30]:  # 最多30只，防滥用
        raw6 = str(code).split('.')[0][-6:]
        cache_key = f'atr14_{raw6}'

        def _fetch(c=raw6):
            bars = fetch_qq_kline_day(c, lmt=20)
            if len(bars) < 15:
                return None
            atr = calc_atr14(bars)
            last_close = bars[-1]['close']
            atr_pct = round(atr / last_close * 100, 2) if atr and last_close else None
            return {
                'atr_14':  atr,
                'atr_pct': atr_pct,
                'close':   last_close,
                'days':    len(bars),
                'date':    bars[-1]['date'],
            }

        val = get_cached(cache_key, _fetch, ttl=300)  # 5分钟缓存
        result[raw6] = val or {'atr_14': None, 'atr_pct': None, 'error': 'data_insufficient'}

    return jsonify({
        'count': len(result),
        'time':  __import__('datetime').datetime.now().isoformat(),
        'data':  result,
    })


# ══════════════════════════════════════════════
# V20.1: Hermes 深度分析 API（供 Telegram 调用）
# ══════════════════════════════════════════════

@app.route('/api/hermes/ask', methods=['POST'])
def hermes_ask():
    """
    Hermes 深度分析接口 — 通过 Tool Use 自主调取数据回答问题。

    POST Body:
        { "question": "今天哪些板块涨的好？" }

    Response:
        { "ok": true, "answer": "...", "elapsed_sec": 12.3 }
    """
    if not check_auth():
        return jsonify({'ok': False, 'error': 'auth_failed'}), 401

    data = request.get_json(force=True, silent=True) or {}
    question = data.get('question', '').strip()
    if not question:
        return jsonify({'ok': False, 'error': 'question is required'}), 400
    if len(question) > 500:
        return jsonify({'ok': False, 'error': 'question too long (max 500)'}), 400

    import os
    base = os.path.dirname(os.path.abspath(__file__))
    cmd = ['python3', os.path.join(base, 'yoga_hermes.py'), 'ask', '--deep', question]

    t0 = time.time()
    try:
        result = subprocess.run(
            cmd, capture_output=True, text=True,
            timeout=120, cwd=base,
            env={**os.environ, 'YOGA_BASE_PATH': base}
        )
        elapsed = round(time.time() - t0, 1)

        # 从输出中提取 AI 回答（在 ─── 分隔线之间的内容）
        output = result.stdout
        answer = ''
        lines = output.split('\n')
        in_answer = False
        answer_lines = []
        for line in lines:
            if '🧠 Hermes 深度分析:' in line:
                in_answer = True
                continue
            if in_answer:
                if line.strip().startswith('─' * 10):
                    if answer_lines:
                        break  # 结束
                    continue
                answer_lines.append(line)

        answer = '\n'.join(answer_lines).strip()

        if not answer:
            # 降级：返回完整输出的后半部分
            answer = output[-2000:].strip() if output else '分析失败'

        return jsonify({
            'ok': True,
            'answer': answer,
            'elapsed_sec': elapsed,
        })

    except subprocess.TimeoutExpired:
        return jsonify({
            'ok': False,
            'error': 'timeout',
            'detail': f'深度分析超时(>120s)',
        }), 504
    except Exception as e:
        return jsonify({
            'ok': False,
            'error': str(e),
        }), 500


# ============================================================
# 路由 1: 个股实时快照 GET /api/kpl/snapshot?code=600519
#         也支持 POST 批量: {"codes": ["600519","000001"]}
# ============================================================
@app.route("/api/kpl/snapshot", methods=["GET", "POST"])
def kpl_snapshot():
    if _kpl_engine is None:
        return jsonify({"ok": False, "reason": "kpl_engine_not_ready"}), 503

    try:
        if request.method == "POST":
            payload = request.get_json(silent=True) or {}
            codes = payload.get("codes") or []
            if not codes:
                return jsonify({"ok": False, "reason": "missing_codes"}), 400
            if not isinstance(codes, list):
                return jsonify({"ok": False, "reason": "codes_must_be_list"}), 400
            data = _kpl_engine.batch_snapshot(codes)
            return jsonify({
                "ok": True,
                "count": len(data),
                "data": data,
            })
        else:
            code = (request.args.get("code") or "").strip()
            if not code:
                return jsonify({"ok": False, "reason": "missing_code"}), 400
            force = request.args.get("force", "0") in ("1", "true", "yes")
            data = _kpl_engine.snapshot(code, force=force)
            return jsonify(data)
    except Exception as e:
        app.logger.exception("kpl_snapshot 异常")
        return jsonify({"ok": False, "reason": f"server_error: {e}"}), 500


# ============================================================
# 路由 2: 市场全景情绪 GET /api/kpl/emotion
#         优先走 Socket 实时,缺则降级 HTTP
# ============================================================
@app.route("/api/kpl/emotion", methods=["GET"])
def kpl_emotion():
    if _kpl_engine is None:
        return jsonify({"ok": False, "reason": "kpl_engine_not_ready"}), 503
    try:
        no_fallback = request.args.get("no_fallback", "0") in ("1", "true", "yes")
        return jsonify(_kpl_engine.emotion(fallback_http=not no_fallback))
    except Exception as e:
        app.logger.exception("kpl_emotion 异常")
        return jsonify({"ok": False, "reason": f"server_error: {e}"}), 500


# ============================================================
# 路由 3: 板块强度监控 GET /api/kpl/block_flow
# ============================================================
@app.route("/api/kpl/block_flow", methods=["GET"])
def kpl_block_flow():
    if _kpl_engine is None:
        return jsonify({"ok": False, "reason": "kpl_engine_not_ready"}), 503
    try:
        return jsonify(_kpl_engine.block_flow())
    except Exception as e:
        app.logger.exception("kpl_block_flow 异常")
        return jsonify({"ok": False, "reason": f"server_error: {e}"}), 500


# ============================================================
# 路由 4 (额外): 龙虎榜实时 GET /api/kpl/dragon_tiger
# ============================================================
@app.route("/api/kpl/dragon_tiger", methods=["GET"])
def kpl_dragon_tiger():
    if _kpl_engine is None:
        return jsonify({"ok": False, "reason": "kpl_engine_not_ready"}), 503
    try:
        return jsonify(_kpl_engine.dragon_tiger())
    except Exception as e:
        return jsonify({"ok": False, "reason": f"server_error: {e}"}), 500


# ============================================================
# 路由 5 (额外): 涨停池 GET /api/kpl/limit_up_pool
# ============================================================
@app.route("/api/kpl/limit_up_pool", methods=["GET"])
def kpl_limit_up_pool():
    if _kpl_engine is None:
        return jsonify({"ok": False, "reason": "kpl_engine_not_ready"}), 503
    try:
        return jsonify(_kpl_engine.limit_up_pool())
    except Exception as e:
        return jsonify({"ok": False, "reason": f"server_error: {e}"}), 500


# ============================================================
# 路由 6: 个股 F10 概念题材 GET /api/kpl/stock_f10_concepts?code=300308
#         也支持 POST 批量: {"codes": ["300308", "300502"]}
# ============================================================
@app.route("/api/kpl/stock_f10_concepts", methods=["GET", "POST"])
def kpl_stock_f10_concepts():
    if not check_auth():
        return jsonify({"ok": False, "reason": "unauthorized"}), 401
    if _kpl_engine is None:
        return jsonify({"ok": False, "reason": "kpl_engine_not_ready"}), 503
    try:
        if request.method == "POST":
            payload = request.get_json(silent=True) or {}
            codes = payload.get("codes") or []
            if not isinstance(codes, list):
                return jsonify({"ok": False, "reason": "codes_must_be_list"}), 400
            clean_codes = [str(code).split(".")[0].strip() for code in codes if str(code).strip()]
            if not clean_codes:
                return jsonify({"ok": False, "reason": "missing_codes"}), 400
            data = {code: _kpl_engine.stock_f10_concepts(code) for code in clean_codes[:80]}
            return jsonify({"ok": True, "count": len(data), "data": data})

        code = (request.args.get("code") or "").strip()
        if not code:
            return jsonify({"ok": False, "reason": "missing_code"}), 400
        return jsonify(_kpl_engine.stock_f10_concepts(code))
    except Exception as e:
        app.logger.exception("kpl_stock_f10_concepts 异常")
        return jsonify({"ok": False, "reason": f"server_error: {e}"}), 500


# ============================================================
# 路由 7: 引擎状态 GET /api/kpl/status
# ============================================================
@app.route("/api/kpl/status", methods=["GET"])
def kpl_status():
    if _kpl_engine is None:
        return jsonify({"ok": False, "reason": "kpl_engine_not_ready"}), 503
    return jsonify(_kpl_engine.status())


if __name__ == '__main__':
    # ── 单实例 PID 锁，防止重复启动 ──────────────────────
    import atexit, signal
    PID_FILE = '/tmp/relay_server.pid'

    def _check_single_instance():
        import os, sys
        # systemd 管理时跳过 PID 锁（避免循环重启）
        if os.environ.get("MANAGED_BY_SYSTEMD"):
            return
        if os.path.exists(PID_FILE):
            try:
                old_pid = int(open(PID_FILE).read().strip())
                # 检查进程是否真实存活
                os.kill(old_pid, 0)
                print(f'[relay] ⚠️  已有实例在运行 (PID {old_pid})，自动终止旧进程...')
                os.kill(old_pid, signal.SIGTERM)
                import time; time.sleep(1)
            except (ProcessLookupError, ValueError):
                pass  # 旧进程已不存在，直接覆盖
        # 写入当前 PID
        open(PID_FILE, 'w').write(str(os.getpid()))
        atexit.register(lambda: os.path.exists(PID_FILE) and os.remove(PID_FILE))

    _check_single_instance()
    # ────────────────────────────────────────────────────
    print('=' * 55)
    print('  Jaeger 行情中转服务 v5.1')
    print('  ├─ 腾讯实时行情 (外盘/内盘真实数据)')
    print('  ├─ 东方财富分钟K线 (/api/kline/minute)')
    print('  ├─ Tushare 代理 (/api/tushare)')
    print('  ├─ AkShare 新闻 (/api/akshare/news)')
    print('  ├─ AkShare 北向资金 (/api/akshare/northbound)')
    print('  ├─ AkShare 龙虎榜 (/api/akshare/dragon_tiger)')
    print('  ├─ AkShare 板块流向 (/api/akshare/block_flow)')
    print('  ├─ AkShare 融资融券 (/api/akshare/margin_detail)')
    print('  ├─ AkShare 股东人数 (/api/akshare/holder_count)')
    print('  ├─ AkShare 解禁计划 (/api/akshare/unlock_schedule)')
    print('  ├─ Data Harbor 只读产物 (/api/data_harbor/latest)')
    print('  └─ Hermes 深度分析 (/api/hermes/ask) [V20.1]')
    print('=' * 55)
    app.run(host='0.0.0.0', port=5088, debug=False)
